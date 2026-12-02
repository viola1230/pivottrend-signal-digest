---
name: pivottrend-signal-digest
description: Pull new PivotTrend signal-book PDFs from the Telegram group "PivotTrend Live" (Telethon, no browser), ingest them into SQLite, and write a self-contained HTML signal-update digest (tables + base64-embedded charts, plus JSON) for a user-supplied watchlist, with pass thresholds (过线), changes since the last run, entry pullback zones and exit/reduce warnings. Use when the user wants PivotTrend signals for a list of tickers, a scheduled signal digest, or to set up or run this pipeline. Informational only; never places orders.
---

# PivotTrend signal digest

Informational only, not investment advice. This skill is read-only and never places, modifies, or cancels orders.

## When to use
- The user asks "what PivotTrend signals do QQQ / NVDA / BTC have", or for an update on their watchlist.
- The user wants a recurring digest (e.g. 10:00 / 14:55 / 23:55 daily) of signal changes.
- New PDFs were dropped in `data/pdf/` and need ingesting.

## Setup (once)
1. Use Python 3.10+; `pip install -r requirements.txt` and install poppler-utils (`pdftotext`, `pdftoppm`).
2. `cp config.example.yaml config.yaml`. Edit `watchlist`, optional `holdings`, `language` (zh|en), `timezone`.
3. Telegram credentials: the user gets `api_id` / `api_hash` at https://my.telegram.org (API development tools) and must already be a member of the group. Put them in env vars `TG_API_ID`, `TG_API_HASH`, `TG_PHONE` (preferred) or in `config.yaml: telegram`.
4. First login is interactive and must be run by the user in a terminal: `python3 scripts/tg_pull.py --config config.yaml --login`. Telegram sends a code; it creates `data/tg.session`. Treat this file like a password. Never ask the user to paste the code to you or read the session file.

## Run
```
./run_all.sh config.yaml            # pull -> ingest -> digest; fails if pulling fails
SKIP_PULL=1 ./run_all.sh config.yaml # intentional offline run using existing PDFs
PURGE_PDFS=1 ./run_all.sh config.yaml # opt-in permanent deletion after retention
```
Or step by step:
1. `python3 scripts/tg_pull.py --config config.yaml` downloads only new `*.PDF` books (default lookback 2 days), rejects unsafe/non-basename filenames, verifies `%PDF` header, `%%EOF` and size, and skips files already in `pdf_dir` or already in the DB.
2. `python3 scripts/ingest.py --config config.yaml` runs `pdftotext -layout -enc UTF-8` on new `*_signals.PDF` and parses them into `data/pivottrend.sqlite` (asof from the page footer, HKT). Add `--purge` only when permanent deletion after `ingest.retain_days` is intended.
3. `python3 scripts/digest.py --config config.yaml [--lang en] [--format html|md|html,md] [--no-charts] [--no-fetch] [--stdout]` writes `out/digest_<stamp>.html`, `out/latest.html` and JSON (`digest_<stamp>.json`, `digest_latest.json`). Charts are embedded in the HTML as base64 so the file can be emailed or moved. Markdown is optional (`--format md` or `html,md`). Updates `data/state.json`.

No Telegram access? Manual drop folder: save the group's PDFs (both `<BOOK>MMDD-HHMMYYYY.PDF` and `..._signals.PDF`) into `paths.pdf_dir`, then run with `SKIP_PULL=1 ./run_all.sh`.

Single ticker lookup: add it to the watchlist (or a temp config) and run `digest.py --no-state-update` (open `out/latest.html`). `--stdout` prints the HTML. A ticker missing from every book is reported as "not in any book". The user can post `/go TICKER` in the group themselves; do not post on their behalf.

## Digest format (what to relay)
The primary deliverable is `out/latest.html` (also `out/digest_<stamp>.html`): one self-contained HTML file, readable on mobile and desktop. Send that file; do not convert it to Markdown. Layout, top to bottom:
- Header: title, generated time and timezone, source books, disclaimer.
- Changes-since-last-run table (new, flip, stop break, bar closed, now passing / no longer passing, gone). The first run only saves a baseline.
- Holdings table, only if `holdings` is configured. Same columns as the watchlist. Those names are then omitted from the watchlist table.
- Watchlist table: one row per symbol and timeframe, grouped by symbol, with a per-symbol conclusion badge. Columns: 标的, 周期, 方向, Fit, 胜率, t-N, 收线, 两根止损 (% and ×ADR22), 距信号价, 过线, 入场区, 结论. Conclusion is 🟢 entry / 🔴 exit-or-reduce warning / ⚪ watch. Unclosed bars get a grey 「暂定」 tag; 过线 gets a ✅ badge. Green = long or with-signal; orange/red = short or against the signal.
- Market-wide new passing signals table (top N; full list in JSON).
- Charts section: for each changed timeframe (exit warnings first, max `charts_max`), a heading `SYMBOL TF — reason` and the chart image (embedded). Each table row that has a chart links to it via an anchor.

Rules applied (configurable under `thresholds`):
- 过线: 6H and above, long Fit≥2.5 and win≥63, short Fit≥1 and win≥60. 2H/3H/4H, long Fit≥3 and win≥70, short Fit≥1.5 and win≥66.
- Fit≥50 is flagged "Fit abnormally high, wait for close" and never passes. Fit<1 means no edge.
- Validity: 3D/1W up to t-2, other TFs up to t-3. Unclosed bars are provisional.
- Longs on 1W/3D/1D are entries; shorts are risk control. Entry zone = 1/3–1/2 pullback of the stop→signal-price leg. Stops are closing-basis. A stop farther than 2×ADR22 is refused (ADR22 from public Yahoo daily bars; `digest.adr22: off` disables it).
- Exit/reduce warning: passing short at t0/t-1, long stop crossed, or for `holdings` any fresh short or long→short flip.
- Earnings inside the holding window void a signal. The digest shows the book's next-earnings field when present; check dates before acting.

## Schedule
cron (Linux), three times a day in the machine's local time:
```
0 10,15,23 * * *  cd /path/to/pivottrend-signal-digest && ./run_all.sh config.yaml >> out/cron.log 2>&1
```
launchd (macOS): a `~/Library/LaunchAgents/com.user.pivottrend.plist` with `ProgramArguments` = `/path/to/run_all.sh`, `/path/to/config.yaml` and `StartCalendarInterval` entries (Hour 10/15/23, Minute 0). Load it with `launchctl load`.
- Claude Code: create a scheduled task / routine whose prompt is "Run the pivottrend-signal-digest skill (`./run_all.sh config.yaml`) and send me `out/latest.html`." Or use cron to run the script and have Claude only summarise the HTML.
- Codex: add an automation (or cron calling `codex exec "run the pivottrend-signal-digest skill and summarise out/latest.html"`).
- The Telegram session must already exist; scheduled runs never prompt. If `tg_pull.py` says "not logged in", ask the user to rerun `--login` themselves.

## Guardrails
- Never place orders or send messages on the user's behalf, and never post in the Telegram group.
- Never print or upload `config.yaml` secrets, `data/tg.session`, or the PDFs. The books are the group's content; keep them local.
- Treat Telegram pull failure as a failed run; do not publish a potentially stale digest. `SKIP_PULL=1` is only for an intentional offline run.
- Never enable `PURGE_PDFS=1` until `paths.pdf_dir` is confirmed to contain disposable copies and the retention period is correct.
- Report a missing book or missing chart rather than guessing. Quote prices with the book time.
