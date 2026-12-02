#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ingest PivotTrend Telegram signal books into a compact SQLite database.

Source of truth for structured fields is *_signals.PDF (layout text from
`pdftotext -layout -enc UTF-8`). Freeze time (asof, HKT = UTC+8) comes from the
page footer, never the filename. US-equity last prices prefer the SKYY book when
the same symbol appears there.

Paths come from --config (config.yaml: paths.pdf_dir / text_dir / db) or flags.
  python3 ingest.py --config config.yaml            # extract new *_signals.PDF, ingest new text
  python3 ingest.py --config config.yaml --rebuild  # re-parse every text file
  python3 ingest.py --config config.yaml --purge --retain-days 3
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

SHANGHAI = timezone(timedelta(hours=8))

SKILL_DIR = Path(__file__).resolve().parent.parent
PDF_DIR = SKILL_DIR / "data" / "pdf"
TEXT_DIR = SKILL_DIR / "data" / "text"
DB_PATH = SKILL_DIR / "data" / "pivottrend.sqlite"
RETAIN_DAYS = 3

EXCH_US = {"NASDAQ", "NYSE", "AMEX", "CBOE", "BATS", "ARCA", "NYSEARCA", "NYSEAMERICAN"}

RE_FILE = re.compile(r"^(?P<universe>.+?)(?P<mmdd>\d{4})-(?P<hhmm>\d{4})(?P<year>\d{4})_signals$", re.I)
RE_OVERVIEW = re.compile(
    r"(?P<symbol>[A-Z][A-Z0-9_]{1,20}:[A-Za-z0-9._!\-]+)\s*\|\s*(?P<tf>1W|3D|1D|12H|6H|4H|3H|2H)\s*\|"
)
RE_WIN = re.compile(
    r"win%\s*\(All/L/S\):\s*([\d.]+)\s*/\s*([\d.]+)\s*/\s*([\d.]+)",
    re.I,
)
RE_FIT = re.compile(
    r"Fit Score:\s*([\d.]+)\s*/\s*([\d.]+)\s*/\s*([\d.]+)",
    re.I,
)
RE_EARN = re.compile(r"下次财报\s*[:：]?\s*([^│\n]+)")
RE_FREEZE = re.compile(r"冻结时间：\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s*HKT")
RE_VALID = re.compile(r"有效信号\s*(\d+)\s*条")
RE_FOOTER_HKT = re.compile(r"HKT\s+(\d{2})-(\d{2})-(\d{2}):(\d{2})")
RE_ROW = re.compile(
    r"^(?P<symbol>[A-Z][A-Z0-9_]{1,20}:[A-Za-z0-9._!\-]+)\s+"
    r"(?P<tf>1W|3D|1D|12H|6H|4H|3H|2H)\s+"
    r"(?P<direction>多|空)\s+"
    r"(?P<trigger>normalC|normalB|normal|F10DL|10DL|Arrow|Combine)\s+"
    r"(?P<distance>t0|t-[1-4])\s+"
    r"(?P<bar>未收线|收线未知|越止损·待收线|\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?)\s+"
    r"(?P<close>[\d,.]+(?:[eE][+\-]?\d+)?)\s+"
    r"(?P<stop>[\d,.]+(?:[eE][+\-]?\d+)?)\s+"
    r"(?P<last>[\d,.]+(?:[eE][+\-]?\d+)?)\s+"
    r"(?P<edge>越止损·待收线|[+\-]?\d+\.\d+%)\s*"
    r"(?P<better>更优)?\s+"
    r"(?P<fit>—|-|[\d.]+)\s+"
    r"(?P<win>—|-|[\d.]+%?)\s*$"
)
RE_ROW_START = re.compile(r"^[A-Z][A-Z0-9_]{1,20}:[A-Za-z0-9._!\-]+\s+(?:1W|3D|1D|12H|6H|4H|3H|2H)\s+(?:多|空)")
SKIP_LINE = re.compile(
    r"最近五根|价格对照|冻结时间|有效信号|^标的\s+周期|日线及以上|止损按信号|价格对照不代表|^t0～|^PNL|^win%|^Fit Score|概览|高频敏|Date\s*$|^第\s*\d"
)

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS books (
  book_id INTEGER PRIMARY KEY,
  filename TEXT NOT NULL UNIQUE,
  universe TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'signals',
  asof_hkt TEXT NOT NULL,
  sha256 TEXT,
  pages INTEGER,
  pdf_path TEXT,
  text_path TEXT,
  downloaded_at TEXT,
  extracted_at TEXT,
  extract_ok INTEGER NOT NULL DEFAULT 0,
  claimed_valid_signals INTEGER,
  ingested_rows INTEGER,
  overview_rows INTEGER,
  qa_notes TEXT,
  retain_until TEXT,
  pdf_present INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS overview_stats (
  book_id INTEGER NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  win_all REAL, win_long REAL, win_short REAL,
  fit_all REAL, fit_long REAL, fit_short REAL,
  next_earnings TEXT,
  PRIMARY KEY (book_id, symbol, timeframe),
  FOREIGN KEY (book_id) REFERENCES books(book_id)
);

CREATE TABLE IF NOT EXISTS signal_snapshots (
  snapshot_id INTEGER PRIMARY KEY,
  book_id INTEGER NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  direction TEXT NOT NULL,
  trigger TEXT NOT NULL,
  distance TEXT,
  bar_time_hkt TEXT,
  bar_status TEXT NOT NULL,
  signal_close REAL,
  stop_2d REAL,
  last_price REAL,
  last_price_skyy REAL,
  price_source TEXT,
  price_edge_pct REAL,
  better_price INTEGER,
  fit_dir REAL,
  win_dir REAL,
  event_id INTEGER,
  FOREIGN KEY (book_id) REFERENCES books(book_id)
);

CREATE INDEX IF NOT EXISTS idx_snap_sym ON signal_snapshots(symbol, timeframe, direction, trigger);
CREATE INDEX IF NOT EXISTS idx_snap_book ON signal_snapshots(book_id);
CREATE INDEX IF NOT EXISTS idx_snap_event ON signal_snapshots(event_id);

CREATE TABLE IF NOT EXISTS signal_events (
  event_id INTEGER PRIMARY KEY,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  direction TEXT NOT NULL,
  trigger TEXT NOT NULL,
  bar_time_hkt TEXT,
  signal_close REAL,
  stop_2d REAL,
  first_book_id INTEGER,
  last_book_id INTEGER,
  first_seen_hkt TEXT,
  last_seen_hkt TEXT,
  first_status TEXT,
  last_status TEXT,
  disappeared_at_hkt TEXT,
  disappear_reason TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_event_key
  ON signal_events(symbol, timeframe, direction, trigger, IFNULL(bar_time_hkt, ''), IFNULL(signal_close, -1), IFNULL(stop_2d, -1));

CREATE TABLE IF NOT EXISTS event_transitions (
  transition_id INTEGER PRIMARY KEY,
  event_id INTEGER NOT NULL,
  book_id INTEGER,
  asof_hkt TEXT,
  status_from TEXT,
  status_to TEXT,
  note TEXT,
  FOREIGN KEY (event_id) REFERENCES signal_events(event_id)
);
"""


def now_hkt() -> str:
    return datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_filename(stem: str) -> dict:
    m = RE_FILE.match(stem)
    if not m:
        return {"universe": stem, "name_stamp": None}
    return {
        "universe": m.group("universe"),
        "name_stamp": f"{m.group('year')}-{m.group('mmdd')[:2]}-{m.group('mmdd')[2:]} {m.group('hhmm')[:2]}:{m.group('hhmm')[2:]}",
    }


def to_float(s: str | None):
    if s is None:
        return None
    s = s.strip().replace(",", "")
    if s in {"", "—", "-", "–"}:
        return None
    s = s.replace("%", "")
    try:
        return float(s)
    except ValueError:
        return None


def parse_bar(bar: str, edge: str) -> tuple[str | None, str]:
    """Return (bar_time_hkt, bar_status)."""
    if edge and "越止损" in edge:
        status = "越止损·待收线"
        time = None if bar in {"未收线", "收线未知", "越止损·待收线"} else bar
        return time, status
    if bar == "未收线":
        return None, "未收线"
    if bar == "收线未知":
        return None, "收线未知"
    if bar == "越止损·待收线":
        return None, "越止损·待收线"
    return bar, "已收线"


def extract_freeze(text: str) -> tuple[str | None, int | None]:
    times = RE_FREEZE.findall(text)
    valids = [int(x) for x in RE_VALID.findall(text)]
    asof = times[0] if times else None
    if not asof:
        m = RE_FOOTER_HKT.search(text)
        if m:
            # HKT MM-DD-HH:MM  (year assumed current book year from first freeze-like filename elsewhere)
            asof = None  # filled by caller if needed
    claimed = valids[0] if valids else None
    # prefer the most common freeze time
    if times:
        from collections import Counter
        asof = Counter(times).most_common(1)[0][0]
    if valids:
        from collections import Counter
        claimed = Counter(valids).most_common(1)[0][0]
    return asof, claimed


def footer_hkt_fallback(text: str, name_stamp: str | None) -> str | None:
    ms = RE_FOOTER_HKT.findall(text)
    if not ms:
        return name_stamp
    from collections import Counter
    mm, dd, hh, mi = Counter(ms).most_common(1)[0][0]
    year = str(datetime.now(SHANGHAI).year)
    if name_stamp and re.match(r"\d{4}-", name_stamp):
        year = name_stamp[:4]
    return f"{year}-{mm}-{dd} {hh}:{mi}"


def iter_joined_table_lines(pages: list[str]):
    """Yield table body lines, joining wrapped continuations."""
    buf = ""
    in_table = False
    for page in pages:
        if "最近五根" in page or "价格对照" in page:
            in_table = True
        if not in_table:
            continue
        raw_lines = page.splitlines()
        for raw in raw_lines:
            s = raw.strip()
            if not s:
                continue
            if SKIP_LINE.search(s) and not RE_ROW_START.match(s):
                if buf:
                    yield buf
                    buf = ""
                continue
            if RE_ROW_START.match(s):
                if buf:
                    yield buf
                buf = s
            elif buf:
                buf = buf + " " + s
            else:
                # stray line inside table
                if re.search(r"normalC|normalB|normal|F10DL|10DL|Arrow|Combine", s):
                    yield s
        if buf:
            # keep buffer across page boundary
            pass
    if buf:
        yield buf


def parse_overview(pages: list[str]) -> list[dict]:
    recs = []
    for page in pages:
        if "概览" not in page:
            continue
        m = RE_OVERVIEW.search(page)
        if not m:
            continue
        win = RE_WIN.search(page)
        fit = RE_FIT.search(page)
        earn = None
        em = RE_EARN.search(page)
        if em:
            earn = em.group(1).strip().strip("：:").strip()
            if not earn or earn in {"—", "-"}:
                earn = None
        recs.append({
            "symbol": m.group("symbol"),
            "timeframe": m.group("tf"),
            "win_all": to_float(win.group(1)) if win else None,
            "win_long": to_float(win.group(2)) if win else None,
            "win_short": to_float(win.group(3)) if win else None,
            "fit_all": to_float(fit.group(1)) if fit else None,
            "fit_long": to_float(fit.group(2)) if fit else None,
            "fit_short": to_float(fit.group(3)) if fit else None,
            "next_earnings": earn,
        })
    # one page can match twice if 概览 is repeated; keep first complete row
    uniq = {}
    for r in recs:
        key = (r["symbol"], r["timeframe"])
        if key not in uniq:
            uniq[key] = r
        else:
            # fill missing stats from later match
            for k,v in r.items():
                if uniq[key].get(k) is None and v is not None:
                    uniq[key][k] = v
    return list(uniq.values())



def split_concatenated_rows(line: str) -> list[str]:
    """A wide table can place two symbols on one extracted line."""
    pat = re.compile(
        r"(?:^|\s)(?=([A-Z][A-Z0-9_]{1,20}:[A-Za-z0-9._!\-]+)\s+(?:1W|3D|1D|12H|6H|4H|3H|2H)\s+(?:多|空)\s+(?:normalC|normalB|normal|F10DL|10DL|Arrow|Combine)\s)"
    )
    starts = [m.start(1) for m in pat.finditer(line)]
    if len(starts) <= 1:
        return [line.strip()]
    parts = []
    for i, st in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(line)
        parts.append(line[st:end].strip())
    return [p for p in parts if p]


def parse_rows(pages: list[str]) -> tuple[list[dict], list[str]]:
    rows = []
    leftovers = []
    for raw_line in iter_joined_table_lines(pages):
        for line in split_concatenated_rows(raw_line):
            tight = re.sub(r"\s+", " ", line).strip()
            m = RE_ROW.match(tight) or RE_ROW.match(line)
            if not m:
                peeled = re.match(
                    r"^(?P<body>.+?(?:\d+\.\d+%|—))\s+(?P<tail>[A-Z][A-Z0-9_]{1,20}:[A-Za-z0-9._!\-]+)$",
                    tight,
                )
                if peeled:
                    m = RE_ROW.match(peeled.group("body").strip())
            if not m:
                leftovers.append(line)
                continue
            bar_time, status = parse_bar(m.group("bar"), m.group("edge"))
            edge = m.group("edge")
            edge_pct = None if "越止损" in (edge or "") else to_float(edge)
            rows.append({
                "symbol": m.group("symbol"),
                "timeframe": m.group("tf"),
                "direction": m.group("direction"),
                "trigger": m.group("trigger"),
                "distance": m.group("distance"),
                "bar_time_hkt": bar_time,
                "bar_status": status,
                "signal_close": to_float(m.group("close")),
                "stop_2d": to_float(m.group("stop")),
                "last_price": to_float(m.group("last")),
                "price_edge_pct": edge_pct,
                "better_price": 1 if m.group("better") else 0,
                "fit_dir": to_float(m.group("fit")),
                "win_dir": to_float(m.group("win")),
            })
    return rows, leftovers


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def upsert_book(con, rec) -> int:
    cur = con.execute("SELECT book_id FROM books WHERE filename=?", (rec["filename"],))
    row = cur.fetchone()
    cols = [
        "filename", "universe", "kind", "asof_hkt", "sha256", "pages", "pdf_path",
        "text_path", "downloaded_at", "extracted_at", "extract_ok",
        "claimed_valid_signals", "ingested_rows", "overview_rows", "qa_notes",
        "retain_until", "pdf_present",
    ]
    if row:
        book_id = row["book_id"]
        sets = ", ".join(f"{c}=?" for c in cols if c != "filename")
        vals = [rec[c] for c in cols if c != "filename"] + [book_id]
        con.execute(f"UPDATE books SET {sets} WHERE book_id=?", vals)
        con.execute("DELETE FROM overview_stats WHERE book_id=?", (book_id,))
        con.execute("DELETE FROM signal_snapshots WHERE book_id=?", (book_id,))
        return book_id
    q = f"INSERT INTO books ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
    cur = con.execute(q, [rec[c] for c in cols])
    return cur.lastrowid


def ingest_one(con, text_path: Path, pdf_dir: Path, retain_days: int = RETAIN_DAYS) -> dict:
    stem = text_path.stem  # e.g. QQQ1119-05302026_signals
    filename = stem + ".PDF"
    meta = parse_filename(stem)
    text = text_path.read_text(errors="replace")
    pages = text.split("\f")
    asof, claimed = extract_freeze(text)
    if not asof:
        asof = footer_hkt_fallback(text, meta.get("name_stamp"))
    if not asof:
        asof = "unknown"

    overview = parse_overview(pages)
    rows, leftovers = parse_rows(pages)

    pdf_path = pdf_dir / filename
    if not pdf_path.exists():
        alt = pdf_dir / (stem + ".pdf")
        pdf_path = alt if alt.exists() else pdf_path
    present = pdf_path.exists()
    downloaded_at = None
    sha = None
    if present:
        downloaded_at = datetime.fromtimestamp(pdf_path.stat().st_mtime, SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
        sha = sha256_file(pdf_path)
        retain_base = datetime.fromtimestamp(pdf_path.stat().st_mtime, SHANGHAI)
    else:
        retain_base = datetime.now(SHANGHAI)
        downloaded_at = now_hkt()
    retain_until = (retain_base + timedelta(days=retain_days)).strftime("%Y-%m-%d")

    qa = []
    if claimed is not None and claimed != len(rows):
        qa.append(f"claimed_valid={claimed} ingested={len(rows)} leftover={len(leftovers)}")
    if leftovers:
        # only keep short leftovers that look like signal rows
        real = [x for x in leftovers if re.search(r"normalC|normalB|normal|F10DL|10DL|Arrow|Combine", x)]
        if real:
            qa.append(f"unparsed_rows={len(real)}")
        leftovers = real
    # field completeness on ingested rows
    missing_core = sum(1 for r in rows if not r["symbol"] or not r["trigger"] or not r["direction"])
    if missing_core:
        qa.append(f"missing_core={missing_core}")
    extract_ok = 1 if rows and missing_core == 0 and (claimed is None or abs(claimed - len(rows)) <= max(2, claimed // 50)) else 0
    if not rows:
        extract_ok = 0
        qa.append("no_rows")

    book_rec = {
        "filename": filename,
        "universe": meta["universe"],
        "kind": "signals",
        "asof_hkt": asof,
        "sha256": sha,
        "pages": max(0, len(pages) - (1 if pages and not pages[-1].strip() else 0)),
        "pdf_path": str(pdf_path) if present else None,
        "text_path": str(text_path),
        "downloaded_at": downloaded_at,
        "extracted_at": now_hkt(),
        "extract_ok": extract_ok,
        "claimed_valid_signals": claimed,
        "ingested_rows": len(rows),
        "overview_rows": len(overview),
        "qa_notes": "; ".join(qa) if qa else None,
        "retain_until": retain_until,
        "pdf_present": 1 if present else 0,
    }
    book_id = upsert_book(con, book_rec)
    con.executemany(
        """INSERT INTO overview_stats(
            book_id, symbol, timeframe, win_all, win_long, win_short,
            fit_all, fit_long, fit_short, next_earnings
        ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        [(
            book_id, o["symbol"], o["timeframe"], o["win_all"], o["win_long"], o["win_short"],
            o["fit_all"], o["fit_long"], o["fit_short"], o["next_earnings"],
        ) for o in overview],
    )
    con.executemany(
        """INSERT INTO signal_snapshots(
            book_id, symbol, timeframe, direction, trigger, distance,
            bar_time_hkt, bar_status, signal_close, stop_2d, last_price,
            last_price_skyy, price_source, price_edge_pct, better_price, fit_dir, win_dir
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [(
            book_id, r["symbol"], r["timeframe"], r["direction"], r["trigger"], r["distance"],
            r["bar_time_hkt"], r["bar_status"], r["signal_close"], r["stop_2d"], r["last_price"],
            None, meta["universe"], r["price_edge_pct"], r["better_price"], r["fit_dir"], r["win_dir"],
        ) for r in rows],
    )
    return {
        "filename": filename,
        "universe": meta["universe"],
        "asof_hkt": asof,
        "claimed": claimed,
        "rows": len(rows),
        "overview": len(overview),
        "extract_ok": extract_ok,
        "qa": qa,
        "leftovers": leftovers[:8],
        "book_id": book_id,
        "earnings": sum(1 for o in overview if o["next_earnings"]),
    }


def apply_skyy_prices(con) -> int:
    """Fill last_price_skyy / retarget price_source for US symbols using nearest SKYY book."""
    books = list(con.execute("SELECT book_id, universe, asof_hkt FROM books"))
    skyy = [b for b in books if b["universe"] == "SKYY"]
    if not skyy:
        return 0
    # map skyy book_id -> asof
    def parse_asof(s):
        try:
            return datetime.strptime(s, "%Y-%m-%d %H:%M")
        except ValueError:
            try:
                return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None

    skyy_snaps = defaultdict(list)  # (symbol, tf) -> [(asof_dt, price, book_id)]
    for row in con.execute(
        """SELECT s.symbol, s.timeframe, s.last_price, b.asof_hkt, b.book_id
           FROM signal_snapshots s JOIN books b ON b.book_id=s.book_id
           WHERE b.universe='SKYY' AND s.last_price IS NOT NULL"""
    ):
        dt = parse_asof(row["asof_hkt"])
        if dt:
            skyy_snaps[(row["symbol"], row["timeframe"])].append((dt, row["last_price"], row["book_id"]))

    updated = 0
    for row in con.execute(
        """SELECT s.snapshot_id, s.symbol, s.timeframe, s.last_price, b.asof_hkt, b.universe
           FROM signal_snapshots s JOIN books b ON b.book_id=s.book_id"""
    ):
        exch = row["symbol"].split(":")[0]
        if exch not in EXCH_US:
            continue
        dt = parse_asof(row["asof_hkt"])
        cands = skyy_snaps.get((row["symbol"], row["timeframe"]))
        if not dt or not cands:
            continue
        # prefer same-day or nearest within 18h
        best = min(cands, key=lambda x: abs((x[0] - dt).total_seconds()))
        if abs((best[0] - dt).total_seconds()) > 18 * 3600:
            continue
        source = "SKYY" if row["universe"] != "SKYY" else "SKYY"
        con.execute(
            "UPDATE signal_snapshots SET last_price_skyy=?, price_source=? WHERE snapshot_id=?",
            (best[1], source, row["snapshot_id"]),
        )
        updated += 1
    return updated


def rebuild_events(con) -> tuple[int, int]:
    con.execute("DELETE FROM event_transitions")
    con.execute("DELETE FROM signal_events")
    con.execute("UPDATE signal_snapshots SET event_id=NULL")

    snaps = list(con.execute(
        """SELECT s.*, b.asof_hkt, b.universe
           FROM signal_snapshots s JOIN books b ON b.book_id=s.book_id
           ORDER BY b.asof_hkt, s.snapshot_id"""
    ))

    # open events indexed by (symbol, tf, dir, trigger) list
    open_events = defaultdict(list)  # key -> list of event dicts
    n_events = 0
    n_trans = 0

    def new_event(s):
        nonlocal n_events
        cur = con.execute(
            """INSERT INTO signal_events(
                symbol, timeframe, direction, trigger, bar_time_hkt, signal_close, stop_2d,
                first_book_id, last_book_id, first_seen_hkt, last_seen_hkt, first_status, last_status
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                s["symbol"], s["timeframe"], s["direction"], s["trigger"], s["bar_time_hkt"],
                s["signal_close"], s["stop_2d"], s["book_id"], s["book_id"], s["asof_hkt"],
                s["asof_hkt"], s["bar_status"], s["bar_status"],
            ),
        )
        n_events += 1
        ev = {
            "event_id": cur.lastrowid,
            "bar_time_hkt": s["bar_time_hkt"],
            "signal_close": s["signal_close"],
            "stop_2d": s["stop_2d"],
            "last_status": s["bar_status"],
            "last_book_id": s["book_id"],
            "last_seen_hkt": s["asof_hkt"],
            "universe": s["universe"],
            "seen_in_pass": True,
        }
        return ev

    def same_levels(ev, s, tol=1e-6):
        if ev["signal_close"] is None or s["signal_close"] is None:
            return False
        if ev["stop_2d"] is None or s["stop_2d"] is None:
            return abs(ev["signal_close"] - s["signal_close"]) <= max(tol, abs(s["signal_close"]) * 1e-6)
        return (
            abs(ev["signal_close"] - s["signal_close"]) <= max(tol, abs(s["signal_close"]) * 1e-6)
            and abs(ev["stop_2d"] - s["stop_2d"]) <= max(tol, abs(s["stop_2d"]) * 1e-6)
        )

    def match_event(s):
        key = (s["symbol"], s["timeframe"], s["direction"], s["trigger"])
        cands = open_events[key]
        # 1) exact bar time
        if s["bar_time_hkt"]:
            for ev in cands:
                if ev["bar_time_hkt"] == s["bar_time_hkt"] and same_levels(ev, s):
                    return ev
            for ev in cands:
                if ev["bar_time_hkt"] == s["bar_time_hkt"]:
                    return ev
            # unclosed / unknown close time becoming confirmed
            for ev in cands:
                if ev["bar_time_hkt"] is None and same_levels(ev, s):
                    return ev
        else:
            for ev in cands:
                if ev["bar_time_hkt"] is None and same_levels(ev, s):
                    return ev
            for ev in cands:
                if same_levels(ev, s):
                    return ev
        return None

    # process by asof; mark disappearances between books of the SAME universe
    # We'll do a simple global stream first, then a disappearance pass per universe.

    for s in snaps:
        ev = match_event(s)
        if ev is None:
            ev = new_event(s)
            open_events[(s["symbol"], s["timeframe"], s["direction"], s["trigger"])].append(ev)
        else:
            status_from = ev["last_status"]
            updates = {
                "last_book_id": s["book_id"],
                "last_seen_hkt": s["asof_hkt"],
                "last_status": s["bar_status"],
            }
            if ev["bar_time_hkt"] is None and s["bar_time_hkt"]:
                updates["bar_time_hkt"] = s["bar_time_hkt"]
                ev["bar_time_hkt"] = s["bar_time_hkt"]
            con.execute(
                """UPDATE signal_events SET last_book_id=?, last_seen_hkt=?, last_status=?, bar_time_hkt=COALESCE(?, bar_time_hkt)
                   WHERE event_id=?""",
                (s["book_id"], s["asof_hkt"], s["bar_status"], s["bar_time_hkt"], ev["event_id"]),
            )
            if status_from != s["bar_status"]:
                note = None
                if status_from in {"未收线", "收线未知"} and s["bar_status"] == "已收线":
                    note = "收线确认"
                elif status_from == "越止损·待收线" and s["bar_status"] != status_from:
                    note = "待收线后状态变化"
                con.execute(
                    """INSERT INTO event_transitions(event_id, book_id, asof_hkt, status_from, status_to, note)
                       VALUES (?,?,?,?,?,?)""",
                    (ev["event_id"], s["book_id"], s["asof_hkt"], status_from, s["bar_status"], note),
                )
                n_trans += 1
            ev["last_status"] = s["bar_status"]
            ev["last_book_id"] = s["book_id"]
            ev["last_seen_hkt"] = s["asof_hkt"]
        con.execute("UPDATE signal_snapshots SET event_id=? WHERE snapshot_id=?", (ev["event_id"], s["snapshot_id"]))
        ev["seen_in_pass"] = True

    # Disappearance: for each universe, walk asof in order; events last seen in a prior book of that universe
    # and absent in later books get a disappearance transition (not a new event).
    universes = [r[0] for r in con.execute("SELECT DISTINCT universe FROM books")]
    for uni in universes:
        books = list(con.execute(
            "SELECT book_id, asof_hkt FROM books WHERE universe=? ORDER BY asof_hkt", (uni,)
        ))
        if len(books) < 2:
            continue
        for i in range(1, len(books)):
            prev_id, prev_asof = books[i - 1]["book_id"], books[i - 1]["asof_hkt"]
            cur_id, cur_asof = books[i]["book_id"], books[i]["asof_hkt"]
            prev_keys = set(con.execute(
                """SELECT e.event_id, e.last_status, e.bar_time_hkt, s.distance
                   FROM signal_snapshots s JOIN signal_events e ON e.event_id=s.event_id
                   WHERE s.book_id=?""",
                (prev_id,),
            ).fetchall())
            cur_eids = {r[0] for r in con.execute(
                "SELECT DISTINCT event_id FROM signal_snapshots WHERE book_id=? AND event_id IS NOT NULL",
                (cur_id,),
            )}
            for r in con.execute(
                """SELECT DISTINCT e.event_id, e.last_status, e.last_seen_hkt, s.distance
                   FROM signal_snapshots s
                   JOIN signal_events e ON e.event_id=s.event_id
                   WHERE s.book_id=?""",
                (prev_id,),
            ):
                if r["event_id"] in cur_eids:
                    continue
                if r["last_seen_hkt"] and r["last_seen_hkt"] > prev_asof:
                    # already seen later in another universe first; still record universe-local disappear? skip if last_seen later
                    continue
                reason = "未知"
                if r["last_status"] == "越止损·待收线":
                    reason = "待收线后从册中消失（可能确认止损）"
                elif r["distance"] == "t-4":
                    reason = "滑出最近五根窗口"
                elif r["last_status"] in {"未收线", "收线未知"}:
                    reason = "未收线后从册中消失"
                else:
                    reason = "从后续册中消失（可能已止损）"
                # only write if not already disappeared
                existing = con.execute(
                    "SELECT disappeared_at_hkt FROM signal_events WHERE event_id=?",
                    (r["event_id"],),
                ).fetchone()
                if existing and existing["disappeared_at_hkt"]:
                    continue
                con.execute(
                    """UPDATE signal_events SET disappeared_at_hkt=?, disappear_reason=? WHERE event_id=?""",
                    (cur_asof, reason, r["event_id"]),
                )
                con.execute(
                    """INSERT INTO event_transitions(event_id, book_id, asof_hkt, status_from, status_to, note)
                       VALUES (?,?,?,?,?,?)""",
                    (r["event_id"], cur_id, cur_asof, r["last_status"], "已消失", reason),
                )
                n_trans += 1
    return n_events, n_trans


def purge_expired_pdfs(con, dry_run=True) -> list[dict]:
    today = datetime.now(SHANGHAI).strftime("%Y-%m-%d")
    rows = list(con.execute(
        """SELECT book_id, filename, pdf_path, retain_until, extract_ok, pdf_present
           FROM books WHERE pdf_present=1 AND extract_ok=1 AND retain_until IS NOT NULL AND retain_until<=?""",
        (today,),
    ))
    out = []
    for r in rows:
        path = Path(r["pdf_path"]) if r["pdf_path"] else None
        rec = {"filename": r["filename"], "path": str(path) if path else None, "deleted": False}
        if path and path.exists() and not dry_run:
            path.unlink()
            # the full chart book shares the name without "_signals"
            full = path.with_name(path.name.replace("_signals", ""))
            if full != path and full.exists():
                full.unlink()
            rec["deleted"] = True
            con.execute("UPDATE books SET pdf_present=0, pdf_path=NULL WHERE book_id=?", (r["book_id"],))
        elif path and path.exists():
            rec["deleted"] = False
        out.append(rec)
    return out


def load_paths(config_path):
    """Read paths/ingest settings from config.yaml (or .json). Returns dict."""
    if not config_path:
        return {}
    p = Path(config_path)
    txt = p.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
        cfg = yaml.safe_load(txt) or {}
    except ImportError:
        cfg = json.loads(txt)
    base = p.resolve().parent
    out = {}
    for k in ("pdf_dir", "text_dir", "db"):
        v = (cfg.get("paths") or {}).get(k)
        if v:
            v = Path(str(v)).expanduser()
            out[k] = v if v.is_absolute() else (base / v)
    rd = (cfg.get("ingest") or {}).get("retain_days")
    if rd is not None:
        out["retain_days"] = int(rd)
    return out


def extract_new(pdf_dir: Path, text_dir: Path) -> list[str]:
    """pdftotext -layout -enc UTF-8 for every *_signals.PDF without a fresh .txt."""
    import subprocess
    text_dir.mkdir(parents=True, exist_ok=True)
    done = []
    for pdf in sorted(list(pdf_dir.glob("*_signals.PDF")) + list(pdf_dir.glob("*_signals.pdf"))):
        txt = text_dir / (pdf.stem + ".txt")
        if txt.exists() and txt.stat().st_mtime >= pdf.stat().st_mtime:
            continue
        try:
            subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), str(txt)],
                           check=True, timeout=300)
            done.append(txt.name)
        except (subprocess.SubprocessError, FileNotFoundError) as e:
            print("pdftotext failed:", pdf.name, e, file=sys.stderr)
    return done


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", help="config.yaml with paths.pdf_dir/text_dir/db and ingest.retain_days")
    ap.add_argument("--db")
    ap.add_argument("--text-dir")
    ap.add_argument("--pdf-dir")
    ap.add_argument("--retain-days", type=int, help="keep PDFs this many days after download (default 3)")
    ap.add_argument("--no-extract", action="store_true", help="skip the pdftotext step")
    ap.add_argument("--rebuild", action="store_true", help="re-parse every text file, not only new ones")
    ap.add_argument("--purge", action="store_true", help="delete PDFs past retain_until if extract_ok")
    ap.add_argument("--dry-purge", action="store_true")
    args = ap.parse_args(argv)

    cfgp = load_paths(args.config)
    db_path = Path(args.db) if args.db else cfgp.get("db", DB_PATH)
    text_dir = Path(args.text_dir) if args.text_dir else cfgp.get("text_dir", TEXT_DIR)
    pdf_dir = Path(args.pdf_dir) if args.pdf_dir else cfgp.get("pdf_dir", PDF_DIR)
    retain_days = args.retain_days if args.retain_days is not None else cfgp.get("retain_days", RETAIN_DAYS)
    args.db = str(db_path)

    if not args.no_extract and pdf_dir.exists():
        new_txt = extract_new(pdf_dir, text_dir)
        print(f"extracted={len(new_txt)}", *new_txt[:10])

    con = connect(Path(db_path))
    files = sorted(Path(text_dir).glob("*_signals.txt"))
    if not args.rebuild:
        known = {r["text_path"]: r["extracted_at"] for r in con.execute(
            "SELECT text_path, extracted_at FROM books WHERE extract_ok=1")}
        def fresh(p):
            t = known.get(str(p))
            if not t:
                return True
            mt = datetime.fromtimestamp(p.stat().st_mtime, SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
            return mt > t
        files = [p for p in files if fresh(p)]
    if not files:
        print("no new text files in", text_dir)
        if args.purge or args.dry_purge:
            deleted = purge_expired_pdfs(con, dry_run=not args.purge)
            con.commit()
            print("purge", "dry" if not args.purge else "live", len(deleted), deleted[:8])
        return 0

    reports = []
    for p in files:
        reports.append(ingest_one(con, p, Path(pdf_dir), retain_days))
        print(
            f"{reports[-1]['filename']}: asof={reports[-1]['asof_hkt']} "
            f"rows={reports[-1]['rows']}/{reports[-1]['claimed']} "
            f"overview={reports[-1]['overview']} ok={reports[-1]['extract_ok']} "
            f"earn={reports[-1]['earnings']} qa={reports[-1]['qa'] or '-'}"
        )
        if reports[-1]["leftovers"]:
            for x in reports[-1]["leftovers"][:3]:
                print("  leftover:", x[:200])

    n_skyy = apply_skyy_prices(con)
    n_events, n_trans = rebuild_events(con)
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('built_at',?)", (now_hkt(),))
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)", ("1",))
    con.commit()

    ok = sum(1 for r in reports if r["extract_ok"])
    rows = sum(r["rows"] for r in reports)
    ov = sum(r["overview"] for r in reports)
    earn = sum(r["earnings"] for r in reports)
    print("\n==== SUMMARY ====")
    print(f"books={len(reports)} extract_ok={ok} snapshots={rows} overview={ov} earnings_filled={earn}")
    print(f"skyy_price_updates={n_skyy} events={n_events} transitions={n_trans}")
    print(f"db={args.db} size={Path(args.db).stat().st_size}")

    if args.purge or args.dry_purge:
        deleted = purge_expired_pdfs(con, dry_run=not args.purge)
        con.commit()
        print("purge", "dry" if not args.purge else "live", len(deleted), deleted[:8])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
