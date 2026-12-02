#!/usr/bin/env python3
"""Build a PivotTrend signal-update digest for a watchlist.

Reads the SQLite DB built by ingest.py (read-only), picks the newest book that
covers each watchlist symbol, compares with the previous run (state.json) and
writes a self-contained HTML file (charts embedded as base64) plus JSON.
Markdown is optional: --format md (or html,md).

  python3 digest.py --config config.yaml [--format html|md|html,md]
                    [--no-charts] [--no-fetch] [--lang en]
                    [--no-state-update] [--stdout]

Informational only, not investment advice. This tool never places orders.
"""
from __future__ import annotations

import argparse
import base64
import html as htmlmod
import json
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ptlib as L  # noqa: E402

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# ------------------------------------------------------------------ i18n
T = {
    "zh": {
        "title": "PivotTrend 信号更新", "gen": "生成", "books": "数据册",
        "disclaimer": "仅供参考，不构成投资建议；本工具只读，从不下单。",
        "changes": "自上次以来的变化", "since": "上次", "nochange": "无变化。",
        "first": "首次运行：已建立基线，下次起报告变化。",
        "watch": "关注名单", "market": "全市场新过线信号", "of": "共",
        "missing": "册里没有（可在群里 /go 该代码）",
        "nosig": "当前无信号", "price": "现价", "book": "册",
        "cols": ["周期", "方向", "Fit", "胜率", "t-N", "收线", "两根止损", "距信号价", "过线", "入场区(1/3–1/2)"],
        "mcols": ["标的", "市场", "周期", "方向", "Fit", "胜率", "t-N", "收线", "现价", "止损", "册时间"],
        "long": "多", "short": "空", "closed": "已收线", "unclosed": "暂定，待收线",
        "unknown": "收线未知", "stoppend": "越止损·待收线",
        "pass": "过线", "nopass": "未过线", "artifact": "Fit 异常偏高，待收线确认",
        "artifact_c": "Fit 异常偏高", "noedge": "Fit<1 无优势", "expired": "已过期",
        "chg": {"new": "新信号", "flip": "翻向", "stop_break": "越止损", "bar_closed": "已收线",
                "pass_on": "转为过线", "pass_off": "不再过线", "gone": "信号消失", "price": "价"},
        "v_entry": "进场", "v_exit": "出场/减仓警示", "v_watch": "观望",
        "r_in_zone": "{tf} 多过线，现价在回踩区 {z}，止损 {stop}（收盘基准）",
        "r_above": "{tf} 多过线，等回踩到 {z} 再进，止损 {stop}",
        "r_deep": "{tf} 多过线但已深过 1/2 线（区间 {z}），等站回区间再看，止损 {stop}",
        "r_unclosed": "{tf} 多过线但未收线，暂定，等收线",
        "r_wide": "{tf} 多过线，但止损/ADR22={k:.2f}×>{mx}×，拒绝",
        "r_expired": "{tf} 多过线但已过有效期（{t}）",
        "r_none": "没有可用的过线多头",
        "r_short": "{tf} 空过线（{t}），止损 {stop}",
        "r_flip": "{tf} 由多翻空",
        "r_wide2": "止损/ADR22={k:.2f}×，超过 {mx}× 上限",
        "r_short_np": "{tf} 新空（{t}，未过线，仅警示），止损 {stop}",
        "r_break": "{tf} 多头越止损 {stop}",
        "r_earn": "；下次财报 {e}，持有期内则信号作废",
        "adr": "止损/ADR22", "charts": "图表", "chart_missing": "缺图",
        "held": "持仓",
        "holdings": "持仓", "watch_note": "持仓已单独列出，此处不重复。",
        "curr": "当前信号", "prov": "暂定", "see_chart": "图",
        "legend": "🟢 顺信号方向 / 🟠 逆信号方向；止损为两根止损，收盘基准；入场区按止损→信号价这段回撤 1/3–1/2。",
        "wcols": ["标的", "周期", "方向", "Fit", "胜率", "t-N", "收线", "两根止损", "距信号价", "过线", "入场区", "结论"],
        "ccols": ["标的", "周期", "变化", "方向", "Fit", "胜率", "t-N", "收线", "止损", "过线"],
    },
    "en": {
        "title": "PivotTrend signal update", "gen": "Generated", "books": "Books",
        "disclaimer": "Informational only, not investment advice; read-only, never places orders.",
        "changes": "Changes since last run", "since": "last run", "nochange": "No changes.",
        "first": "First run: baseline saved; changes are reported from the next run.",
        "watch": "Watchlist", "market": "Market-wide new passing signals", "of": "of",
        "missing": "not in any book (post /go <ticker> in the group)",
        "nosig": "no current signal", "price": "last", "book": "book",
        "cols": ["TF", "Dir", "Fit", "Win%", "t-N", "Bar", "2-bar stop", "vs signal", "Pass", "Entry zone (1/3–1/2)"],
        "mcols": ["Symbol", "Market", "TF", "Dir", "Fit", "Win%", "t-N", "Bar", "Last", "Stop", "Book time"],
        "long": "long", "short": "short", "closed": "closed", "unclosed": "provisional, bar not closed",
        "unknown": "close unknown", "stoppend": "stop crossed, wait close",
        "pass": "PASS", "nopass": "no", "artifact": "Fit abnormally high, wait for close",
        "artifact_c": "Fit abnormally high", "noedge": "Fit<1 no edge", "expired": "expired",
        "chg": {"new": "new", "flip": "flip", "stop_break": "stop break", "bar_closed": "bar closed",
                "pass_on": "now passing", "pass_off": "no longer passing", "gone": "gone", "price": "px"},
        "v_entry": "ENTRY", "v_exit": "EXIT/REDUCE WARNING", "v_watch": "WATCH",
        "r_in_zone": "{tf} long passes, price inside pullback zone {z}, stop {stop} (closing basis)",
        "r_above": "{tf} long passes; wait for pullback to {z}, stop {stop}",
        "r_deep": "{tf} long passes but price is below the 1/2 line (zone {z}); wait to reclaim, stop {stop}",
        "r_unclosed": "{tf} long passes but bar not closed (provisional)",
        "r_wide": "{tf} long passes but stop/ADR22={k:.2f}x > {mx}x, refused",
        "r_expired": "{tf} long passes but expired ({t})",
        "r_none": "no usable passing long",
        "r_short": "{tf} short passes ({t}), stop {stop}",
        "r_flip": "{tf} flipped long→short",
        "r_wide2": "stop/ADR22={k:.2f}x exceeds the {mx}x cap",
        "r_short_np": "{tf} new short ({t}, not passing, warning only), stop {stop}",
        "r_break": "{tf} long stop {stop} crossed",
        "r_earn": "; next earnings {e}, void if inside the holding window",
        "adr": "stop/ADR22", "charts": "Charts", "chart_missing": "chart missing",
        "held": "held",
        "holdings": "Holdings", "watch_note": "Holdings are listed in the table above and are not repeated here.",
        "curr": "current signal", "prov": "provisional", "see_chart": "chart",
        "legend": "🟢 moving with the signal / 🟠 against it; stops are 2-bar, closing basis; entry zone = 1/3–1/2 pullback of the stop→signal-price leg.",
        "wcols": ["Symbol", "TF", "Dir", "Fit", "Win%", "t-N", "Bar", "2-bar stop", "vs signal", "Pass", "Entry zone", "Verdict"],
        "ccols": ["Symbol", "TF", "Change", "Dir", "Fit", "Win%", "t-N", "Bar", "Stop", "Pass"],
    },
}


def tz_of(cfg):
    if ZoneInfo:
        try:
            return ZoneInfo(cfg["timezone"])
        except Exception:
            pass
    return L.HKT


def hkt_to_local(s: str, tz) -> str:
    try:
        d = datetime.strptime(s[:16], "%Y-%m-%d %H:%M").replace(tzinfo=L.HKT)
        return d.astimezone(tz).strftime("%m-%d %H:%M")
    except (ValueError, TypeError):
        return s or "?"


# ------------------------------------------------------------------ DB reads
def open_ro(db: Path):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def skip_pair(universe: str, symbol: str) -> bool:
    return symbol.startswith(L.SKIP_IN_UNIVERSE.get(universe, ()) or ("\x00",))


def resolve_watch(con, cfg):
    """-> list of {name, symbols[]}; matches exact ticker or base ticker (strips USDT.P/USDT/USD)."""
    all_syms = [r[0] for r in con.execute(
        "SELECT DISTINCT symbol FROM overview_stats UNION SELECT DISTINCT symbol FROM signal_snapshots")]
    aliases = {k.upper(): v for k, v in L.DEFAULT_ALIASES.items()}
    aliases.update({str(k).upper(): v for k, v in (cfg.get("aliases") or {}).items()})
    inc_tok = cfg["digest"].get("include_tokens", True)
    out = []
    for e in cfg.get("watchlist") or []:
        if isinstance(e, dict):
            name = str(e.get("symbol") or e.get("name"))
            al = e.get("aliases")
        else:
            name, al = str(e), None
        key = name.upper()
        if al is None and ":" in name:
            al = [name]
        if al is None:
            al = aliases.get(key)
        if al:
            syms = [s for s in al if s in all_syms]
        else:
            syms = [s for s in all_syms if L.ticker_of(s).upper() == key]
            if inc_tok:
                syms += [s for s in all_syms if s not in syms and s.split(":")[0] in ("OKX", "BINANCE")
                         and L.base_ticker(s).upper() == key]
        out.append({"name": name, "symbols": sorted(set(syms), key=lambda s: (":" in s and s.split(":")[0] in ("OKX", "BINANCE"), s))})
    return out


def latest_book_for(con, sym, cfg=None):
    """Newest book covering sym; preferred universes (e.g. cash books for US stocks) win."""
    rows = con.execute(
        """SELECT book_id, universe, asof_hkt, filename, pdf_path FROM books
           WHERE book_id IN (SELECT book_id FROM overview_stats WHERE symbol=?
                             UNION SELECT book_id FROM signal_snapshots WHERE symbol=?)
           ORDER BY asof_hkt DESC, book_id DESC""", (sym, sym)).fetchall()
    rows = [dict(r) for r in rows]
    ok = [r for r in rows if not skip_pair(r["universe"], sym)] or rows
    pref = ((cfg or {}).get("digest") or {}).get("prefer_universes") or {}
    ex = sym.split(":")[0] if ":" in sym else ""
    group = "US" if ex in L.STOCK_EX else ex
    want = pref.get(group) or []
    best = [r for r in ok if r["universe"] in want]
    return (best or ok or [None])[0]


def overview(con, book_id, sym):
    return {r["timeframe"]: dict(r) for r in con.execute(
        "SELECT * FROM overview_stats WHERE book_id=? AND symbol=?", (book_id, sym))}


def sig_rows(con, book_id, sym, ov, cfg):
    recs = []
    for r in con.execute("SELECT * FROM signal_snapshots WHERE book_id=? AND symbol=?", (book_id, sym)):
        fit, win = r["fit_dir"], r["win_dir"]
        o = ov.get(r["timeframe"])
        if o and (fit is None or win is None):
            if r["direction"] == "多":
                fit = o["fit_long"] if fit is None else fit
                win = o["win_long"] if win is None else win
            else:
                fit = o["fit_short"] if fit is None else fit
                win = o["win_short"] if win is None else win
        n = L.dist_n(r["distance"])
        px = r["last_price_skyy"] if r["last_price_skyy"] is not None else r["last_price"]
        recs.append({"tf": r["timeframe"], "dir": r["direction"], "trigger": r["trigger"],
                     "distance": r["distance"], "n": n, "bar_time": r["bar_time_hkt"],
                     "status": r["bar_status"], "close": r["signal_close"], "stop": r["stop_2d"],
                     "price": px, "fit": fit, "win": win})
    return recs


# ------------------------------------------------------------------ per-signal analysis
def analyse(rec, cfg, adr):
    tf, d, n = rec["tf"], rec["dir"], rec["n"]
    fit, win = rec["fit"], rec["win"]
    closed = L.is_closed(rec["status"], n)
    px, c, st = rec["price"], rec["close"], rec["stop"]
    a = dict(rec)
    a["closed"] = closed
    a["passed"] = L.pass_gate(tf, d, fit, win, cfg)
    a["artifact"] = L.is_artifact(fit, cfg)
    a["no_edge"] = fit is not None and float(fit) < float(cfg["thresholds"]["no_edge_fit"])
    a["expired"] = n > L.max_valid(tf, cfg)
    a["pct"] = None
    a["with_signal"] = None
    if px is not None and c:
        a["pct"] = (px - c) / c * 100
        a["with_signal"] = (a["pct"] >= 0) if d == "多" else (a["pct"] <= 0)
    broke = rec["status"] == "越止损·待收线"
    if px is not None and st is not None:
        broke = broke or (px < st if d == "多" else px > st)
    a["stop_broken"] = broke
    a["zone"] = None
    a["zone_pos"] = None
    if c is not None and st is not None and c != st:
        leg = c - st
        z13, z12 = c - leg / 3, c - leg / 2
        lo, hi = sorted((z13, z12))
        a["zone"] = [lo, hi]
        if px is not None:
            if broke:
                a["zone_pos"] = "broken"
            elif lo <= px <= hi:
                a["zone_pos"] = "in"
            elif (d == "多" and px > hi) or (d == "空" and px < lo):
                a["zone_pos"] = "before"  # not yet pulled back
            else:
                a["zone_pos"] = "deep"
    a["stop_adr"] = None
    if adr and st is not None:
        ref = px if a["zone_pos"] == "in" else (a["zone"][1] if a["zone"] and d == "多" else (a["zone"][0] if a["zone"] else px))
        if ref is not None:
            a["stop_adr"] = abs(ref - st) / adr
    return a


def pick_latest(recs):
    by = defaultdict(list)
    for r in recs:
        by[r["tf"]].append(r)
    for tf in by:
        by[tf].sort(key=lambda r: r["bar_time"] or "", reverse=True)
        by[tf].sort(key=lambda r: r["n"])
    return by


def sig_key(a):
    return f'{a["dir"]}|{a["bar_time"] or ""}|{a["close"]}|{a["stop"]}'


def verdict(sym_entries, cfg, held, t, earn):
    """sym_entries: list of (symbol, {tf: [analysed recs newest first]})."""
    th = cfg["thresholds"]
    warns, entries, watch = [], [], []
    multi = len(sym_entries) > 1
    for sym, by in sym_entries:
        pre = (L.ticker_of(sym) + " ") if multi else ""
        for tf in L.TFS:
            lst = by.get(tf) or []
            if not lst:
                continue
            a = lst[0]
            if a["dir"] == "空" and a["passed"] and a["n"] <= 1:
                warns.append(pre + t["r_short"].format(tf=tf, t=a["distance"], stop=L.fmt_p(a["stop"])))
            if a["dir"] == "空" and held and a["n"] <= 1 and not a["passed"]:
                warns.append(pre + t["r_short_np"].format(tf=tf, t=a["distance"], stop=L.fmt_p(a["stop"])))
            if a["dir"] == "空" and len(lst) > 1 and lst[1]["dir"] == "多" and lst[1]["n"] <= 3 and (held or a["passed"]):
                warns.append(pre + t["r_flip"].format(tf=tf))
            longs = [x for x in lst if x["dir"] == "多"]
            if longs and longs[0]["stop_broken"] and longs[0] is a:
                warns.append(pre + t["r_break"].format(tf=tf, stop=L.fmt_p(a["stop"])))
            if tf not in th["entry_tfs"]:
                continue
            for x in longs[:1]:
                if not x["passed"]:
                    continue
                z = f'{L.fmt_p(x["zone"][0])}–{L.fmt_p(x["zone"][1])}' if x["zone"] else "—"
                kw = dict(tf=tf, z=z, stop=L.fmt_p(x["stop"]), t=x["distance"])
                if x["expired"]:
                    watch.append(pre + t["r_expired"].format(**kw))
                elif x["stop_broken"]:
                    continue
                elif not x["closed"]:
                    msg = pre + t["r_unclosed"].format(**kw)
                    if x["stop_adr"] is not None and x["stop_adr"] > float(th["max_stop_adr"]):
                        msg += ("；" if t is T["zh"] else "; ") + t["r_wide2"].format(k=x["stop_adr"], mx=th["max_stop_adr"])
                    watch.append(msg)
                elif x["stop_adr"] is not None and x["stop_adr"] > float(th["max_stop_adr"]):
                    watch.append(pre + t["r_wide"].format(k=x["stop_adr"], mx=th["max_stop_adr"], **kw))
                elif x["zone_pos"] == "in":
                    entries.append(pre + t["r_in_zone"].format(**kw))
                elif x["zone_pos"] == "deep":
                    watch.append(pre + t["r_deep"].format(**kw))
                else:
                    watch.append(pre + t["r_above"].format(**kw))
    seen = set()
    warns = [w for w in warns if not (w in seen or seen.add(w))]
    tail = t["r_earn"].format(e=earn) if earn else ""
    zh = t is T["zh"]
    sep, join = ("：", "；") if zh else (": ", "; ")
    if warns:
        return "exit", t["v_exit"] + sep + join.join(warns[:4]) + tail
    if entries:
        return "entry", t["v_entry"] + sep + entries[0] + tail
    return "watch", t["v_watch"] + sep + (watch[0] if watch else t["r_none"]) + tail


# ------------------------------------------------------------------ changes
def diff(prev: dict | None, cur: dict | None, t):
    """prev/cur: compact state for one (symbol, tf). Returns list of change codes."""
    if not prev and not cur:
        return []
    if prev and not cur:
        return ["gone"]
    if not prev:
        return ["new"]
    out = []
    if prev["dir"] != cur["dir"]:
        out.append("flip")
    elif prev["key"] != cur["key"]:
        out.append("new")
    else:
        if not prev["closed"] and cur["closed"]:
            out.append("bar_closed")
    if cur["stop_broken"] and not prev.get("stop_broken"):
        out.append("stop_break")
    if cur["passed"] and not prev.get("passed"):
        out.append("pass_on")
    elif prev.get("passed") and not cur["passed"] and "flip" not in out and "new" not in out:
        out.append("pass_off")
    return out


def compact(a):
    return {"dir": a["dir"], "key": sig_key(a), "closed": a["closed"], "passed": a["passed"],
            "stop_broken": a["stop_broken"], "distance": a["distance"], "fit": a["fit"], "win": a["win"]}


# ------------------------------------------------------------------ charts
_PAGES: dict = {}


def chart_for(book: dict, sym: str, tf: str, pdf_dir: Path, out_dir: Path, dpi: int):
    name = book["filename"].replace("_signals", "")
    full = None
    for c in (pdf_dir / name, pdf_dir / name.replace(".PDF", ".pdf")):
        if c.exists():
            full = c
            break
    if full is None:
        return None
    if full not in _PAGES:
        try:
            txt = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(full), "-"],
                                 check=True, capture_output=True, timeout=300).stdout.decode("utf-8", "replace")
        except (subprocess.SubprocessError, FileNotFoundError):
            return None
        _PAGES[full] = txt.split("\f")
    tick = re.escape(L.ticker_of(sym))
    rx = re.compile(r"(?<![A-Za-z0-9.])" + tick + r"(?![A-Za-z0-9.!])[^\n|]{0,80}\|\s*" + re.escape(tf) + r"\s*\|")
    pg = next((i + 1 for i, p in enumerate(_PAGES[full]) if rx.search(p)), None)
    if pg is None:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    fn = out_dir / f"{sym.replace(':', '_').replace('.', '_').replace('!', '')}_{tf}"
    try:
        subprocess.run(["pdftoppm", "-r", str(dpi), "-singlefile", "-png", "-f", str(pg), "-l", str(pg),
                        str(full), str(fn)], check=True, timeout=120)
    except (subprocess.SubprocessError, FileNotFoundError):
        return None
    return str(fn) + ".png"


# ------------------------------------------------------------------ formatting
def fmt_dir(d, t):
    return t["long"] if d == "多" else t["short"]


def fmt_bar(a, t):
    if a["status"] == "越止损·待收线":
        return t["stoppend"]
    if a["closed"]:
        return t["closed"]
    if a["status"] == "收线未知":
        return t["unknown"] + "·" + t["unclosed"]
    return t["unclosed"]


def fmt_pass(a, t):
    if a["artifact"]:
        return t["artifact"] if not a["closed"] else t["artifact_c"]
    if a["passed"]:
        s = "✅ " + t["pass"]
    else:
        s = t["nopass"]
    if a["no_edge"]:
        s += f' ({t["noedge"]})'
    if a["expired"]:
        s += f' ({t["expired"]})'
    return s


def fmt_pct(a):
    if a["pct"] is None:
        return "—"
    mark = "🟢" if a["with_signal"] else "🟠"
    return f'{mark}{a["pct"]:+.1f}%'


def fmt_stop(a, t):
    s = L.fmt_p(a["stop"])
    if a["price"] is not None and a["stop"] is not None and a["price"]:
        s += f' ({abs(a["price"] - a["stop"]) / a["price"] * 100:.1f}%)'
    if a["stop_adr"] is not None:
        s += f' · {a["stop_adr"]:.2f}×ADR'
    return s


def fmt_zone(a):
    if not a["zone"]:
        return "—"
    return f'{L.fmt_p(a["zone"][0])}–{L.fmt_p(a["zone"][1])}'


def fmt_num(x, nd=2):
    return "—" if x is None else f"{float(x):.{nd}f}"


# ------------------------------------------------------------------ market-wide
def market_new(con, cfg, exclude: set, t):
    books = {}
    for r in con.execute("SELECT universe, book_id, asof_hkt, filename FROM books ORDER BY asof_hkt"):
        books[r["universe"]] = dict(r)
    want = {"long": "多", "short": "空"}
    dirs = {want[d] for d in cfg["digest"].get("market_new_directions", ["long"]) if d in want}
    best = {}
    for uni, b in books.items():
        syms = [r[0] for r in con.execute("SELECT DISTINCT symbol FROM signal_snapshots WHERE book_id=?", (b["book_id"],))]
        for sym in syms:
            if sym in exclude or skip_pair(uni, sym):
                continue
            ov = overview(con, b["book_id"], sym)
            by = pick_latest(sig_rows(con, b["book_id"], sym, ov, cfg))
            for tf, lst in by.items():
                a = analyse(lst[0], cfg, None)
                win_n = L.max_valid(tf, cfg) if tf in ("3D", "1W") else 1
                if a["dir"] not in dirs or not a["passed"] or a["n"] > win_n or a["stop_broken"]:
                    continue
                k = (sym, tf)
                if k not in best or b["asof_hkt"] > best[k]["asof"]:
                    a.update(symbol=sym, asof=b["asof_hkt"], universe=uni)
                    best[k] = a
    items = sorted(best.values(), key=lambda a: (-L.TF_RANK.get(a["tf"], 0), -(a["fit"] or 0)))
    return items


# ------------------------------------------------------------------ main
def build(cfg, allow_fetch=True, charts=True, update_state=True):
    lang = cfg.get("language", "zh")
    t = T.get(lang, T["zh"])
    tz = tz_of(cfg)
    P = cfg["paths"]
    db = Path(P["db"])
    if not db.exists():
        raise SystemExit(f"DB not found: {db} (run ingest.py first)")
    con = open_ro(db)
    state_p = Path(P["state"])
    prev_state = json.loads(state_p.read_text()) if state_p.exists() else None
    prev_sigs = (prev_state or {}).get("signals", {})
    now = datetime.now(tz)
    stamp = now.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(P["output_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    chart_dir = out_dir / f"charts_{stamp}"
    held = {str(h).upper() for h in (cfg.get("holdings") or [])}
    tfs_keep = set(cfg["digest"].get("timeframes") or L.TFS)
    use_adr = cfg["digest"].get("adr22", "yahoo") == "yahoo"

    watch = resolve_watch(con, cfg)
    res = {"generated": now.strftime("%Y-%m-%d %H:%M"), "timezone": cfg["timezone"], "language": lang,
           "first_run": prev_state is None, "previous": (prev_state or {}).get("generated"),
           "watchlist": [], "changes": [], "market_new": [], "books": {}, "charts": []}
    new_state = {}
    covered = set()
    for w in watch:
        entry = {"name": w["name"], "held": w["name"].upper() in held, "symbols": [], "missing": not w["symbols"]}
        sym_entries = []
        earn = None
        for sym in w["symbols"]:
            covered.add(sym)
            book = latest_book_for(con, sym, cfg)
            if not book:
                continue
            res["books"][book["universe"]] = book["asof_hkt"]
            ov = overview(con, book["book_id"], sym)
            for o in ov.values():
                earn = earn or o.get("next_earnings")
            recs = [r for r in sig_rows(con, book["book_id"], sym, ov, cfg) if r["tf"] in tfs_keep]
            adr, ysym = (L.get_adr22(sym, Path(P["cache_dir"]), allow_fetch) if use_adr and recs else (None, None))
            by = {tf: [analyse(r, cfg, adr) for r in lst] for tf, lst in pick_latest(recs).items()}
            sym_entries.append((sym, by))
            price = next((a["price"] for lst in by.values() for a in lst if a["price"] is not None), None)
            tf_rows = []
            tfs_present = sorted(set(ov) | set(by), key=lambda x: -L.TF_RANK.get(x, 0))
            for tf in tfs_present:
                if tf not in tfs_keep:
                    continue
                lst = by.get(tf) or []
                a = lst[0] if lst else None
                key = f"{sym}|{tf}"
                cur_c = compact(a) if a else None
                if cur_c:
                    new_state[key] = cur_c
                ch = [] if prev_state is None else diff(prev_sigs.get(key), cur_c, t)
                others = [x for x in lst[1:] if a and x["dir"] != a["dir"]][:1]
                row = {"tf": tf, "signal": a, "opposite": others[0] if others else None, "changes": ch}
                if ch:
                    res["changes"].append({"name": w["name"], "symbol": sym, "tf": tf, "changes": ch, "signal": a,
                                           "prev": prev_sigs.get(key)})
                tf_rows.append(row)
            entry["symbols"].append({"symbol": sym, "market": L.market_label(sym, lang),
                                     "book": book["filename"], "universe": book["universe"],
                                     "asof_hkt": book["asof_hkt"], "price": price, "adr22": adr,
                                     "adr_source": ysym if adr else None, "tfs": tf_rows, "_book": book})
        # gone keys for this name's symbols
        if prev_state is not None:
            done = {(c["symbol"], c["tf"]) for c in res["changes"]}
            for key, pv in prev_sigs.items():
                sym, tf = key.split("|", 1)
                if (sym, tf) in done:
                    continue
                if sym in w["symbols"] and key not in new_state and tf in tfs_keep:
                    res["changes"].append({"name": w["name"], "symbol": sym, "tf": tf, "changes": ["gone"],
                                           "signal": None, "prev": pv})
        kind, text = verdict(sym_entries, cfg, entry["held"], t, earn)
        entry["verdict"], entry["verdict_text"], entry["next_earnings"] = kind, text, earn
        res["watchlist"].append(entry)

    # charts
    if charts and cfg["digest"].get("charts", True):
        only_changed = cfg["digest"].get("charts_changed_only", True) and prev_state is not None
        dpi = int(cfg["digest"].get("chart_dpi", 110))
        cap = int(cfg["digest"].get("charts_max", 15))
        todo = []
        for e in res["watchlist"]:
            for s in e["symbols"]:
                for row in s["tfs"]:
                    if not row["signal"] or (only_changed and not row["changes"]):
                        continue
                    # exit warnings first, then higher timeframes
                    todo.append(((e["verdict"] != "exit"), -L.TF_RANK.get(row["tf"], 0), s, row, e))
        todo.sort(key=lambda x: (x[0], x[1]))
        for _, _, s, row, e in todo[:cap]:
            png = chart_for(s["_book"], s["symbol"], row["tf"], Path(P["pdf_dir"]), chart_dir, dpi)
            anchor = chart_anchor(s["symbol"], row["tf"])
            parts = []
            if row["changes"]:
                parts.append("/".join(t["chg"][x] for x in row["changes"]))
            if e["verdict"] == "exit":
                parts.append(t["v_exit"])
            if not parts:
                parts.append(t["curr"])
            row["chart"] = png
            row["chart_id"] = anchor
            res["charts"].append({
                "symbol": s["symbol"], "tf": row["tf"], "png": png, "id": anchor,
                "reason": " · ".join(parts), "name": e["name"], "verdict": e["verdict"],
                "changes": row["changes"],
            })
    for e in res["watchlist"]:
        for s in e["symbols"]:
            s.pop("_book", None)

    if cfg["digest"].get("market_new", True):
        res["market_new"] = market_new(con, cfg, covered, t)

    formats = cfg.get("_formats") or ("html",)
    html = render_html(res, cfg, t, tz) if "html" in formats else None
    md = render_md(res, cfg, t, tz) if "md" in formats else None
    primary, primary_path = None, None
    if html is not None:
        (out_dir / f"digest_{stamp}.html").write_text(html, encoding="utf-8")
        (out_dir / "latest.html").write_text(html, encoding="utf-8")
        primary, primary_path = html, out_dir / f"digest_{stamp}.html"
    if md is not None:
        (out_dir / f"digest_{stamp}.md").write_text(md, encoding="utf-8")
        (out_dir / "digest_latest.md").write_text(md, encoding="utf-8")
        if primary_path is None:
            primary, primary_path = md, out_dir / f"digest_{stamp}.md"
    js = json.dumps(res, ensure_ascii=False, indent=1, default=str)
    (out_dir / f"digest_{stamp}.json").write_text(js, encoding="utf-8")
    (out_dir / "digest_latest.json").write_text(js, encoding="utf-8")
    if update_state:
        state_p.parent.mkdir(parents=True, exist_ok=True)
        state_p.write_text(json.dumps({"generated": res["generated"], "signals": new_state}, ensure_ascii=False, indent=1))
    return res, primary, primary_path



def esc(s) -> str:
    return htmlmod.escape("" if s is None else str(s), quote=True)


def chart_anchor(sym: str, tf: str) -> str:
    return "c-" + re.sub(r"[^A-Za-z0-9]+", "_", f"{sym}_{tf}")


def img_data_uri(path: str) -> str | None:
    p = Path(path)
    if not p.exists():
        return None
    return "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode("ascii")


def badge(text, kind):
    return f'<span class="b b-{kind}">{esc(text)}</span>'


def chart_index(res):
    return {(c["symbol"], c["tf"]): c for c in res.get("charts") or []}


def chart_link(cmap, sym, tf, t):
    c = cmap.get((sym, tf))
    if not c:
        return ""
    return f' <a class="clink" href="#{esc(c["id"])}">{esc(t["see_chart"])}</a>'


def dir_html(d, t, extra=""):
    kind = "long" if d == "多" else "short"
    return f'<span class="dir {kind}">{esc(fmt_dir(d, t))}{esc(extra)}</span>'


def bar_html(a, t):
    if a["status"] == "越止损·待收线":
        return badge(t["stoppend"], "warn")
    if a["closed"]:
        return f'<span class="muted">{esc(t["closed"])}</span>'
    return badge(t["prov"], "prov") + (f'<span class="muted"> · {esc(t["unknown"])}</span>' if a["status"] == "收线未知" else "")


def pass_html(a, t):
    bits = []
    if a["artifact"]:
        bits.append(badge(t["artifact"] if not a["closed"] else t["artifact_c"], "warn"))
    elif a["passed"]:
        bits.append(badge("✅ " + t["pass"], "ok"))
    else:
        bits.append(f'<span class="muted">{esc(t["nopass"])}</span>')
    if a["no_edge"]:
        bits.append(f'<span class="muted">({esc(t["noedge"])})</span>')
    if a["expired"]:
        bits.append(badge(t["expired"], "prov"))
    return " ".join(bits)


def pct_html(a):
    if a["pct"] is None:
        return "—"
    cls = "with" if a["with_signal"] else "against"
    mark = "🟢" if a["with_signal"] else "🟠"
    return f'<span class="pct {cls}">{mark}{a["pct"]:+.1f}%</span>'


def verdict_badge(kind, label):
    return badge(label, {"entry": "ok", "exit": "bad", "watch": "prov"}.get(kind, "prov"))


CSS = """
:root {
  --bg:#f4f5f7; --card:#fff; --text:#1a1d23; --muted:#5c6570; --line:#e2e5ea;
  --green:#0d7a45; --green-bg:#e7f6ee; --red:#b42318; --red-bg:#fdecea;
  --orange:#c2410c; --orange-bg:#fff4e8; --grey:#5b6570; --grey-bg:#eef0f3;
  --link:#1d4ed8; --head:#0f172a;
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
        "Hiragino Sans GB", "Noto Sans SC", "Microsoft YaHei", sans-serif;
}
.page { max-width: 1360px; margin: 0 auto; padding: 20px 16px 48px; }
header.hero { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 20px 22px; }
header.hero h1 { margin: 0 0 6px; font-size: 22px; letter-spacing: -0.02em; color: var(--head); }
.meta { color: var(--muted); font-size: 13px; }
.disclaimer {
  margin: 10px 0 0; padding: 8px 10px; background: var(--grey-bg);
  border-radius: 8px; color: var(--muted); font-size: 12.5px;
}
nav { display: flex; flex-wrap: wrap; gap: 8px 14px; margin: 14px 0 6px; font-size: 13px; }
nav a { color: var(--link); text-decoration: none; }
nav a:hover { text-decoration: underline; }
h2 { margin: 28px 0 10px; font-size: 18px; color: var(--head); }
h3.chart-h { margin: 22px 0 8px; font-size: 15px; }
.wrap { overflow-x: auto; -webkit-overflow-scrolling: touch; background: var(--card);
        border: 1px solid var(--line); border-radius: 12px; }
table { border-collapse: collapse; width: 100%; min-width: 1080px; font-size: 13px; }
th, td { padding: 7px 9px; border-bottom: 1px solid var(--line); text-align: left; vertical-align: top; }
th { background: #f7f8fa; color: var(--muted); font-weight: 600; font-size: 11.5px;
     text-transform: none; letter-spacing: .02em; position: sticky; top: 0; z-index: 1; white-space: nowrap; }
td { white-space: nowrap; }
td .sub, td.vcell { white-space: normal; }
td:nth-child(10), td:nth-child(11), td:nth-child(12) { white-space: normal; }
td:first-child { max-width: 18rem; }

tr:last-child td { border-bottom: 0; }
tr.group td { background: #f3f5f8; font-weight: 600; border-top: 2px solid #d8dce3; }
tr.group .sub { font-weight: 400; color: var(--muted); font-size: 12px; margin-top: 2px; }
tr.exit-row td { background: #fff7f6; }
tr.entry-row td { background: #f4fbf6; }
.vcell { max-width: 16rem; font-weight: 400; color: var(--text); font-size: 12.5px; line-height: 1.45; }
.b { display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 11.5px; font-weight: 600; line-height: 1.5; white-space: nowrap; }
.b-ok { background: var(--green-bg); color: var(--green); }
.b-bad { background: var(--red-bg); color: var(--red); }
.b-warn { background: var(--orange-bg); color: var(--orange); }
.b-prov { background: var(--grey-bg); color: var(--grey); }
.dir.long { color: var(--green); font-weight: 600; }
.dir.short { color: var(--red); font-weight: 600; }
.pct.with { color: var(--green); font-weight: 600; }
.pct.against { color: var(--orange); font-weight: 600; }
.muted { color: var(--muted); }
.clink { font-size: 11.5px; color: var(--link); text-decoration: none; margin-left: 2px; white-space: nowrap; }
.clink:hover { text-decoration: underline; }
.note { color: var(--muted); font-size: 12.5px; margin: 8px 0 0; }
figure.chart { margin: 0 0 8px; background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 8px; }
figure.chart img { display: block; width: 100%; height: auto; border-radius: 6px; }
.missing { color: var(--muted); padding: 10px; }
footer { margin-top: 28px; color: var(--muted); font-size: 12px; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
@media (max-width: 720px) {
  .page { padding: 12px 8px 32px; }
  header.hero { padding: 14px; }
  header.hero h1 { font-size: 18px; }
  table { font-size: 12px; min-width: 980px; }
  th, td { padding: 6px 7px; }
}
@media print {
  body { background: #fff; }
  .page { max-width: none; padding: 0; }
  nav { display: none; }
  .wrap { border: 0; }
  figure.chart { break-inside: avoid; }
}
"""


def _chg_codes(changes, t):
    return "/".join(t["chg"][x] for x in changes)


def render_change_table(res, t, tz, cmap):
    if res["first_run"]:
        return f'<p class="note">{esc(t["first"])}</p>'
    if not res["changes"]:
        return f'<p class="note">{esc(t["nochange"])}</p>'
    out = ['<div class="wrap"><table><thead><tr>']
    for c in t["ccols"]:
        out.append(f"<th>{esc(c)}</th>")
    out.append("</tr></thead><tbody>")
    for c in res["changes"]:
        a = c["signal"]
        codes = _chg_codes(c["changes"], t)
        link = chart_link(cmap, c["symbol"], c["tf"], t)
        if a:
            cells = [
                f'<code>{esc(c["symbol"])}</code>',
                esc(c["tf"]) + link,
                badge(codes, "warn" if any(x in c["changes"] for x in ("flip", "stop_break", "pass_off", "gone")) else "ok"),
                dir_html(a["dir"], t),
                esc(fmt_num(a["fit"])),
                esc(fmt_num(a["win"], 1)),
                esc(a["distance"] or "—"),
                bar_html(a, t),
                esc(L.fmt_p(a["stop"])),
                pass_html(a, t),
            ]
        else:
            pv = c["prev"] or {}
            cells = [
                f'<code>{esc(c["symbol"])}</code>',
                esc(c["tf"]),
                badge(codes, "prov"),
                dir_html(pv["dir"], t) if pv.get("dir") else "—",
                esc(fmt_num(pv.get("fit"))),
                esc(fmt_num(pv.get("win"), 1)),
                esc(pv.get("distance") or "—"),
                "—", "—", "—",
            ]
        out.append("<tr>" + "".join(f"<td>{x}</td>" for x in cells) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def render_sig_table(entries, t, tz, cmap, lang):
    """Holdings or watchlist: name banner, then one row per symbol/timeframe.

    标的 is row-spanned for a symbol's timeframes. 结论 sits in the name banner
    (badge + text) so it is not repeated on every row.
    """
    if not entries:
        return ""
    ncols = len(t["wcols"])
    labels = {"entry": t["v_entry"], "exit": t["v_exit"], "watch": t["v_watch"]}
    out = ['<div class="wrap"><table><thead><tr>']
    for c in t["wcols"]:
        out.append(f"<th>{esc(c)}</th>")
    out.append("</tr></thead><tbody>")
    for e in entries:
        icon = {"entry": "🟢", "exit": "🔴", "watch": "⚪"}[e["verdict"]]
        tag = f' {badge(t["held"], "bad")}' if e["held"] else ""
        gcls = {"entry": "entry-row", "exit": "exit-row", "watch": ""}[e["verdict"]]
        out.append(
            f'<tr class="group {gcls}"><td colspan="{ncols}">'
            f'{esc(e["name"])}{tag} {verdict_badge(e["verdict"], icon + " " + labels[e["verdict"]])}'
            f'<div class="sub">{esc(e["verdict_text"])}</div></td></tr>'
        )
        if e["missing"]:
            out.append(f'<tr><td colspan="{ncols}">{esc(t["missing"])}</td></tr>')
            continue
        # flatten to (s, rows)
        groups = []
        for s in e["symbols"]:
            rows = [r for r in s["tfs"] if r["signal"]]
            groups.append((s, rows))
        for s, rows in groups:
            adr = f' · ADR22 {esc(L.fmt_p(s["adr22"]))}' if s["adr22"] else ""
            sub = (f'{esc(s["market"])} · {esc(t["price"])} {esc(L.fmt_p(s["price"]))} · '
                   f'{esc(t["book"])} {esc(s["universe"])} {esc(hkt_to_local(s["asof_hkt"], tz))}{adr}')
            sym_cell = f'<code>{esc(s["symbol"])}</code><div class="sub">{sub}</div>'
            if not rows:
                out.append(
                    f'<tr><td>{sym_cell}</td>'
                    f'<td colspan="{ncols - 2}">{esc(t["nosig"])}</td>'
                    f'<td class="vcell muted">—</td></tr>'
                )
                continue
            span = len(rows)
            for i, r in enumerate(rows):
                a = r["signal"]
                chg = ""
                if r["changes"]:
                    chg = " " + badge("⚡" + _chg_codes(r["changes"], t), "warn")
                opp = ""
                if r["opposite"]:
                    o = r["opposite"]
                    opp = (f' <span class="muted">(+{esc(fmt_dir(o["dir"], t))} {esc(o["distance"])}'
                           + (f' {esc(t["pass"])}' if o["passed"] else "") + ")</span>")
                cells = []
                if i == 0:
                    cells.append(f'<td rowspan="{span}">{sym_cell}</td>')
                cells += [
                    "<td>" + esc(r["tf"]) + chg + chart_link(cmap, s["symbol"], r["tf"], t) + "</td>",
                    "<td>" + dir_html(a["dir"], t) + opp + "</td>",
                    f'<td>{esc(fmt_num(a["fit"]))}</td>',
                    f'<td>{esc(fmt_num(a["win"], 1))}</td>',
                    f'<td>{esc(a["distance"] or "—")}</td>',
                    "<td>" + bar_html(a, t) + "</td>",
                    f'<td>{esc(fmt_stop(a, t))}</td>',
                    "<td>" + pct_html(a) + "</td>",
                    "<td>" + pass_html(a, t) + "</td>",
                    f'<td>{esc(fmt_zone(a))}</td>',
                ]
                if i == 0:
                    cells.append(
                        f'<td class="vcell" rowspan="{span}">'
                        f'{verdict_badge(e["verdict"], icon + " " + labels[e["verdict"]])}</td>'
                    )
                out.append(f'<tr class="{gcls}">' + "".join(cells) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def render_market_table(res, cfg, t, tz):
    items = res.get("market_new") or []
    if not items:
        return ""
    mx = int(cfg["digest"].get("market_new_max", 30))
    title = f'{t["market"]} ({min(mx, len(items))} / {t["of"]} {len(items)})'
    out = [f'<h2 id="market">{esc(title)}</h2>', '<div class="wrap"><table><thead><tr>']
    for c in t["mcols"]:
        out.append(f"<th>{esc(c)}</th>")
    out.append("</tr></thead><tbody>")
    for a in items[:mx]:
        cells = [
            f'<code>{esc(a["symbol"])}</code>',
            esc(L.market_label(a["symbol"], res["language"])),
            esc(a["tf"]),
            dir_html(a["dir"], t),
            esc(fmt_num(a["fit"])),
            esc(fmt_num(a["win"], 1)),
            esc(a["distance"] or "—"),
            bar_html(a, t),
            esc(L.fmt_p(a["price"])),
            esc(L.fmt_p(a["stop"])),
            esc(hkt_to_local(a["asof"], tz)),
        ]
        out.append("<tr>" + "".join(f"<td>{x}</td>" for x in cells) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def render_charts_html(res, t):
    charts = res.get("charts") or []
    if not charts:
        return ""
    out = [f'<h2 id="charts">{esc(t["charts"])}</h2>']
    miss = []
    for c in charts:
        title = f'{c["symbol"]} {c["tf"]} — {c.get("reason") or t["curr"]}'
        out.append(f'<h3 class="chart-h" id="{esc(c["id"])}">{esc(title)}</h3>')
        uri = img_data_uri(c["png"]) if c.get("png") else None
        if uri:
            out.append(f'<figure class="chart"><img src="{uri}" alt="{esc(title)}"></figure>')
        else:
            miss.append(f'{c["symbol"]} {c["tf"]}')
            out.append(f'<p class="missing">{esc(t["chart_missing"])}</p>')
    if miss:
        out.append(f'<p class="note">{esc(t["chart_missing"])} ({len(miss)}): {esc(", ".join(miss))}</p>')
    return "\n".join(out)


def render_html(res, cfg, t, tz) -> str:
    cmap = chart_index(res)
    held_cfg = bool(cfg.get("holdings"))
    held = [e for e in res["watchlist"] if e["held"]]
    watch = [e for e in res["watchlist"] if not e["held"]] if held_cfg else list(res["watchlist"])
    books = ""
    if res["books"]:
        bk = ", ".join(f'{u} {hkt_to_local(a, tz)}' for u, a in sorted(res["books"].items(), key=lambda x: x[1], reverse=True))
        books = f'<div class="meta">{esc(t["books"])}: {esc(bk)}</div>'
    chg_title = t["changes"] + (f' ({t["since"]} {res["previous"]})' if res["previous"] else "")
    nav = ['<nav>']
    nav.append(f'<a href="#changes">{esc(t["changes"])}</a>')
    if held_cfg:
        nav.append(f'<a href="#holdings">{esc(t["holdings"])}</a>')
    nav.append(f'<a href="#watch">{esc(t["watch"])}</a>')
    if res.get("market_new"):
        nav.append(f'<a href="#market">{esc(t["market"])}</a>')
    if res.get("charts"):
        nav.append(f'<a href="#charts">{esc(t["charts"])}</a>')
    nav.append("</nav>")
    parts = [
        "<!DOCTYPE html>",
        f'<html lang="{esc(res["language"])}"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<title>{esc(t["title"])} · {esc(res["generated"])}</title>',
        f"<style>{CSS}</style></head><body><div class='page'>",
        "<header class='hero'>",
        f'<h1>{esc(t["title"])}</h1>',
        f'<div class="meta">{esc(res["generated"])} ({esc(res["timezone"])})</div>',
        books,
        f'<div class="disclaimer">{esc(t["disclaimer"])}</div>',
        "</header>",
        "".join(nav),
        f'<h2 id="changes">{esc(chg_title)}</h2>',
        render_change_table(res, t, tz, cmap),
    ]
    if held_cfg:
        parts.append(f'<h2 id="holdings">{esc(t["holdings"])}</h2>')
        parts.append(render_sig_table(held, t, tz, cmap, res["language"]) or f'<p class="note">{esc(t["missing"])}</p>')
    parts.append(f'<h2 id="watch">{esc(t["watch"])}</h2>')
    if held_cfg and held:
        parts.append(f'<p class="note">{esc(t["watch_note"])}</p>')
    parts.append(render_sig_table(watch, t, tz, cmap, res["language"]))
    parts.append(render_market_table(res, cfg, t, tz))
    parts.append(render_charts_html(res, t))
    parts.append(f'<footer><p>{esc(t["legend"])}</p><p>{esc(t["disclaimer"])}</p></footer>')
    parts.append("</div></body></html>")
    return "\n".join(parts) + "\n"


def render_md(res, cfg, t, tz):
    zh = t is T["zh"]
    L_ = []
    L_.append(f'# {t["title"]} · {res["generated"]} ({res["timezone"]})')
    if res["books"]:
        bk = ", ".join(f"{u} {hkt_to_local(a, tz)}" for u, a in sorted(res["books"].items(), key=lambda x: x[1], reverse=True))
        L_.append(f'{t["books"]}: {bk}')
    L_.append(f'> {t["disclaimer"]}')
    L_.append("")
    L_.append(f'## {t["changes"]}' + (f' ({t["since"]} {res["previous"]})' if res["previous"] else ""))
    if res["first_run"]:
        L_.append(t["first"])
    elif not res["changes"]:
        L_.append(t["nochange"])
    else:
        for c in res["changes"]:
            a = c["signal"]
            codes = "/".join(t["chg"][x] for x in c["changes"])
            if a:
                desc = (f'{fmt_dir(a["dir"], t)} {a["distance"]} Fit {fmt_num(a["fit"])} '
                        f'{fmt_num(a["win"], 1)}% · {fmt_pass(a, t)} · {fmt_bar(a, t)} · '
                        f'{"止损" if zh else "stop"} {L.fmt_p(a["stop"])}')
            else:
                pv = c["prev"] or {}
                desc = f'{"原" if zh else "was"} {fmt_dir(pv.get("dir"), t)} {pv.get("distance", "")}'
            L_.append(f'- **{c["name"]}** `{c["symbol"]}` {c["tf"]}: **{codes}** — {desc}')
    L_.append("")
    L_.append(f'## {t["watch"]}')
    sep = "：" if zh else ": "
    for e in res["watchlist"]:
        tag = f' [{t["held"]}]' if e["held"] else ""
        icon = {"entry": "🟢", "exit": "🔴", "watch": "⚪"}[e["verdict"]]
        L_.append(f'### {e["name"]}{tag} {icon} {e["verdict_text"]}')
        if e["missing"]:
            L_.append(f'- {t["missing"]}')
            continue
        for s in e["symbols"]:
            adr = f' · ADR22 {L.fmt_p(s["adr22"])}' if s["adr22"] else ""
            L_.append(f'`{s["symbol"]}` {s["market"]} · {t["price"]} {L.fmt_p(s["price"])} · '
                      f'{t["book"]} {s["universe"]} {hkt_to_local(s["asof_hkt"], tz)}{adr}')
            rows = [r for r in s["tfs"] if r["signal"]]
            if not rows:
                L_.append(f'- {t["nosig"]}')
                continue
            L_.append("| " + " | ".join(t["cols"]) + " |")
            L_.append("|" + "---|" * len(t["cols"]))
            for r in rows:
                a = r["signal"]
                chg = (" ⚡" + "/".join(t["chg"][x] for x in r["changes"])) if r["changes"] else ""
                opp = ""
                if r["opposite"]:
                    o = r["opposite"]
                    opp = f' (+{fmt_dir(o["dir"], t)} {o["distance"]}{" " + t["pass"] if o["passed"] else ""})'
                L_.append("| " + " | ".join([
                    r["tf"] + chg, fmt_dir(a["dir"], t) + opp, fmt_num(a["fit"]), fmt_num(a["win"], 1),
                    a["distance"] or "—", fmt_bar(a, t), fmt_stop(a, t), fmt_pct(a), fmt_pass(a, t), fmt_zone(a),
                ]) + " |")
        L_.append("")
    if res["market_new"]:
        mx = int(cfg["digest"].get("market_new_max", 30))
        items = res["market_new"]
        L_.append(f'## {t["market"]} ({min(mx, len(items))} / {t["of"]} {len(items)})')
        L_.append("| " + " | ".join(t["mcols"]) + " |")
        L_.append("|" + "---|" * len(t["mcols"]))
        for a in items[:mx]:
            L_.append("| " + " | ".join([
                f'`{a["symbol"]}`', L.market_label(a["symbol"], res["language"]), a["tf"], fmt_dir(a["dir"], t),
                fmt_num(a["fit"]), fmt_num(a["win"], 1), a["distance"], fmt_bar(a, t),
                L.fmt_p(a["price"]), L.fmt_p(a["stop"]), hkt_to_local(a["asof"], tz)]) + " |")
        L_.append("")
    if res["charts"]:
        L_.append(f'## {t["charts"]}')
        miss = [f'{c["symbol"]} {c["tf"]}' for c in res["charts"] if not c["png"]]
        for c in res["charts"]:
            if c["png"]:
                L_.append(f'- {c["symbol"]} {c["tf"]}: {c["png"]}')
        if miss:
            L_.append(f'- {t["chart_missing"]} ({len(miss)}): ' + ", ".join(miss)
                      + (" — 整本 PDF 不在 pdf_dir" if zh else " — full book PDF not in pdf_dir"))
        L_.append("")
    L_.append(("🟢 顺信号方向 / 🟠 逆信号方向；止损为两根止损，收盘基准；入场区按止损→信号价这段回撤 1/3–1/2。"
               if zh else "🟢 moving with the signal / 🟠 against it; stops are 2-bar, closing basis; "
               "entry zone = 1/3–1/2 pullback of the stop→signal-price leg."))
    L_.append(f'_{t["disclaimer"]}_')
    return "\n".join(L_) + "\n"


def parse_formats(s: str):
    allowed = {"html", "md"}
    parts = [p.strip().lower() for p in (s or "html").replace("markdown", "md").split(",") if p.strip()]
    bad = [p for p in parts if p not in allowed]
    if bad or not parts:
        raise SystemExit(f"--format must be html, md, or html,md (got {s!r})")
    return tuple(dict.fromkeys(parts))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(L.SKILL_DIR / "config.yaml"))
    ap.add_argument("--lang", choices=["zh", "en"])
    ap.add_argument("--format", default="html", help="html (default), md, or html,md")
    ap.add_argument("--no-charts", action="store_true")
    ap.add_argument("--no-fetch", action="store_true", help="no network (skip Yahoo ADR22 fetch)")
    ap.add_argument("--no-state-update", action="store_true", help="do not overwrite state.json")
    ap.add_argument("--stdout", action="store_true", help="also print the primary digest (HTML by default)")
    args = ap.parse_args(argv)
    cfg = L.load_config(args.config)
    if args.lang:
        cfg["language"] = args.lang
    cfg["_formats"] = parse_formats(args.format)
    res, text, path = build(cfg, allow_fetch=not args.no_fetch, charts=not args.no_charts,
                            update_state=not args.no_state_update)
    print(f"digest: {path}  (changes={len(res['changes'])} charts={len([c for c in res['charts'] if c['png']])} "
          f"market_new={len(res['market_new'])})")
    if args.stdout and text:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
