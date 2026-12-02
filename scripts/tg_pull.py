#!/usr/bin/env python3
"""Download new PivotTrend signal-book PDFs from a Telegram group (no browser).

Uses Telethon with YOUR OWN Telegram API credentials (https://my.telegram.org ->
API development tools). You must already be a member of the group.

Credentials (env vars win over config.yaml `telegram:`):
  TG_API_ID, TG_API_HASH, TG_PHONE, TG_SESSION (session file path), TG_GROUP (name or id)

  python3 tg_pull.py --config config.yaml --login      # first run, interactive: enter the code Telegram sends
  python3 tg_pull.py --config config.yaml              # scheduled pulls (non-interactive)
  python3 tg_pull.py --config config.yaml --days 3 --dry-run

Only *.PDF documents matching the book-name pattern are fetched. Files already in
pdf_dir, or already ingested (books.filename in the DB), are skipped. Each file is
written to *.part, checked (size == Telegram size, %PDF header, %%EOF trailer), then
renamed. The session file grants account access: keep it private (chmod 600).
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ptlib as L  # noqa: E402

BOOK_RE = re.compile(r"^.+?\d{4}-\d{8}(_signals)?\.pdf$", re.I)


def verify_pdf(path: Path, expected_size: int | None) -> str | None:
    """Return None if OK, else a reason string."""
    size = path.stat().st_size
    if size < 1024:
        return f"too small ({size} B)"
    if expected_size and size != expected_size:
        return f"size {size} != telegram {expected_size}"
    with path.open("rb") as f:
        if f.read(5) != b"%PDF-":
            return "missing %PDF header"
        f.seek(max(0, size - 2048))
        if b"%%EOF" not in f.read():
            return "missing %%EOF trailer (truncated?)"
    return None


def known_in_db(db: Path) -> set[str]:
    if not db.exists():
        return set()
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        names = {r[0] for r in con.execute("SELECT filename FROM books")}
        con.close()
    except sqlite3.Error:
        return set()
    # a full chart book counts as known when its _signals sibling was ingested
    return names | {n.replace("_signals", "") for n in names}


def doc_name(msg) -> str | None:
    f = getattr(msg, "file", None)
    if not f or not f.name:
        return None
    return f.name


def safe_download_name(name: str) -> str | None:
    """Return a safe basename, or None for absolute/traversing/platform-specific paths."""
    if not name or "\x00" in name or "/" in name or "\\" in name:
        return None
    p = Path(name)
    if p.is_absolute() or p.name != name or name in {".", ".."}:
        return None
    return name


async def find_group(client, group):
    g = str(group).strip()
    if re.fullmatch(r"-?\d+", g):
        return await client.get_entity(int(g))
    async for d in client.iter_dialogs():
        if (d.name or "").strip().lower() == g.lower():
            return d.entity
    raise SystemExit(f"group '{g}' not found in your dialogs (join it first, or use its numeric id)")


async def run(cfg, args):
    try:
        from telethon import TelegramClient
    except ImportError:
        raise SystemExit("pip install telethon  (see requirements.txt)")
    tg = cfg.get("telegram") or {}
    api_id = os.environ.get("TG_API_ID") or tg.get("api_id")
    api_hash = os.environ.get("TG_API_HASH") or tg.get("api_hash")
    phone = os.environ.get("TG_PHONE") or tg.get("phone")
    group = os.environ.get("TG_GROUP") or tg.get("group") or "PivotTrend Live"
    session = Path(os.environ.get("TG_SESSION") or tg.get("session") or (L.SKILL_DIR / "data" / "tg.session")).expanduser()
    if not session.is_absolute():
        session = L.SKILL_DIR / session
    if not api_id or not api_hash:
        raise SystemExit("set TG_API_ID / TG_API_HASH (from https://my.telegram.org) or telegram.api_id/api_hash in config")
    session.parent.mkdir(parents=True, exist_ok=True)
    pdf_dir = Path(cfg["paths"]["pdf_dir"])
    pdf_dir.mkdir(parents=True, exist_ok=True)
    known = known_in_db(Path(cfg["paths"]["db"]))
    have = {p.name for p in pdf_dir.iterdir()}

    client = TelegramClient(str(session.with_suffix("")), int(api_id), api_hash)
    if args.login:
        await client.start(phone=phone)  # prompts for the login code (and 2FA password) on the terminal
        try:
            os.chmod(str(session.with_suffix(".session")), 0o600)
        except OSError:
            pass
        print("login ok; session saved to", session.with_suffix(".session"))
    else:
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            raise SystemExit("not logged in: run once with --login in a terminal")
    try:
        ent = await find_group(client, group)
        since = datetime.now(timezone.utc) - timedelta(days=args.days)
        got, skipped, bad = [], 0, []
        async for msg in client.iter_messages(ent, limit=args.limit):
            if msg.date and msg.date < since:
                break
            raw_name = doc_name(msg)
            if not raw_name or not raw_name.lower().endswith(".pdf"):
                continue
            name = safe_download_name(raw_name)
            if name is None:
                print("skip unsafe filename", repr(raw_name), file=sys.stderr)
                continue
            if not BOOK_RE.match(name) and not args.any_pdf:
                continue
            if "(" in name:  # duplicate copies like "X (1).PDF"
                continue
            if name in have or name in known:
                skipped += 1
                continue
            if args.dry_run:
                print("would download", name, msg.file.size)
                continue
            part = pdf_dir / (name + ".part")
            for attempt in range(3):
                try:
                    await client.download_media(msg, file=str(part))
                    why = verify_pdf(part, msg.file.size)
                    if why is None:
                        part.rename(pdf_dir / name)
                        have.add(name)
                        got.append(name)
                        break
                    print(f"retry {name}: {why}", file=sys.stderr)
                except Exception as e:  # network hiccup
                    why = str(e)
                    print(f"retry {name}: {e}", file=sys.stderr)
                if part.exists():
                    part.unlink()
            else:
                bad.append((name, why))
        print(f"downloaded={len(got)} skipped={skipped} failed={len(bad)}")
        for n in got:
            print("  +", n)
        for n, w in bad:
            print("  !", n, w)
        return 0 if not bad else 2
    finally:
        await client.disconnect()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(L.SKILL_DIR / "config.yaml"))
    ap.add_argument("--login", action="store_true", help="interactive first login (creates the session file)")
    ap.add_argument("--days", type=float, default=2, help="look back this many days (default 2)")
    ap.add_argument("--limit", type=int, default=400, help="max messages to scan")
    ap.add_argument("--any-pdf", action="store_true", help="accept PDFs that do not match the book-name pattern")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    cfg = L.load_config(args.config)
    return asyncio.run(run(cfg, args))


if __name__ == "__main__":
    raise SystemExit(main())
