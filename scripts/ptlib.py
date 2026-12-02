#!/usr/bin/env python3
"""Shared helpers for the pivottrend-signal-digest skill.

Config loading, pass thresholds (过线), symbol resolution, and optional daily
bars from Yahoo Finance public chart API for ADR22. Read-only on the SQLite DB.
Adapted from the original PivotTrend toolchain (build_daily_summary / ptplus_lib).
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
HKT = timezone(timedelta(hours=8))  # PivotTrend books stamp asof in HKT (UTC+8)

TFS = ["1W", "3D", "1D", "12H", "6H", "4H", "3H", "2H"]
TF_RANK = {"1W": 8, "3D": 7, "1D": 6, "12H": 5, "6H": 4, "4H": 3, "3H": 2, "2H": 1}
CRYPTO = {"BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT", "LTC", "TRX",
          "SUI", "TON", "PEPE", "SHIB", "HYPE", "ENA", "WLD", "APT", "ARB", "OP", "NEAR", "BCH",
          "UNI", "AAVE", "FIL", "ETC", "ATOM", "INJ", "TIA", "SEI", "ORDI", "XLM", "HBAR", "ICP"}
STOCK_EX = {"NASDAQ", "NYSE", "AMEX", "CBOE", "OTC", "BATS", "ARCA", "NYSEARCA"}
# The XAUUSD book repeats crypto/futures symbols that other books cover better.
SKIP_IN_UNIVERSE = {
    "XAUUSD": ("BINANCE:", "OKX:", "CBOT:", "CFFEX:", "SGX:", "HKEX:", "CME", "EUREX:", "KRX:",
               "NSEIX:", "OSE:", "ICEUS:", "CBOE:"),
}
# Built-in aliases; config `aliases:` and per-entry `aliases:` extend/override these.
DEFAULT_ALIASES = {
    "BTC": ["BINANCE:BTCUSDT"],
    "ETH": ["BINANCE:ETHUSDT"],
    "XAU": ["CAPITALCOM:XAUUSD", "OKX:XAUUSDT.P"],
    "GOLD": ["CAPITALCOM:XAUUSD", "OKX:XAUUSDT.P"],
    "XAG": ["CAPITALCOM:XAGUSD", "OKX:XAGUSDT.P"],
}

DEFAULTS = {
    "language": "zh",
    "timezone": "Asia/Shanghai",
    "paths": {"pdf_dir": "data/pdf", "text_dir": "data/text", "db": "data/pivottrend.sqlite",
              "output_dir": "out", "state": "data/state.json", "cache_dir": "data/cache"},
    "watchlist": [],
    "holdings": [],
    "aliases": {},
    "thresholds": {
        "high": {"long_fit": 2.5, "long_win": 63, "short_fit": 1.0, "short_win": 60},
        "low": {"long_fit": 3.0, "long_win": 70, "short_fit": 1.5, "short_win": 66},
        "low_tfs": ["2H", "3H", "4H"],
        "artifact_fit": 50,
        "no_edge_fit": 1.0,
        "max_valid": {"3D": 2, "1W": 2, "default": 3},
        "entry_tfs": ["1W", "3D", "1D"],
        "max_stop_adr": 2.0,
    },
    "digest": {"timeframes": TFS, "charts": True, "charts_changed_only": True, "chart_dpi": 110,
               "market_new": True, "market_new_max": 30, "market_new_directions": ["long"],
               "adr22": "yahoo", "include_tokens": True, "charts_max": 15,
               "prefer_universes": {"US": ["SKYY", "QQQ", "AXTI", "UUUU"], "CAPITALCOM": ["XAUUSD"]}},
}


def _merge(base, over):
    if not isinstance(base, dict) or not isinstance(over, dict):
        return over if over is not None else base
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(base.get(k), v) if k in base else v
    return out


def load_config(path: str | os.PathLike | None) -> dict:
    cfg = {}
    base = SKILL_DIR
    if path:
        p = Path(path).expanduser()
        txt = p.read_text(encoding="utf-8")
        try:
            import yaml  # type: ignore
            cfg = yaml.safe_load(txt) or {}
        except ImportError:
            cfg = json.loads(txt)  # config may also be JSON
        base = p.resolve().parent
    cfg = _merge(DEFAULTS, cfg)
    for k, v in list(cfg["paths"].items()):
        if v:
            q = Path(str(v)).expanduser()
            cfg["paths"][k] = q if q.is_absolute() else (base / q)
    return cfg


# ------------------------------------------------------------------ gates
def is_artifact(fit, cfg) -> bool:
    try:
        return fit is not None and float(fit) >= float(cfg["thresholds"]["artifact_fit"])
    except (TypeError, ValueError):
        return False


def pass_gate(tf: str, direction: str, fit, win, cfg) -> bool:
    """过线. direction is 多 (long) or 空 (short). Fit>=artifact never passes."""
    if fit is None or win is None or not direction:
        return False
    try:
        fit, win = float(fit), float(win)
    except (TypeError, ValueError):
        return False
    if is_artifact(fit, cfg):
        return False
    th = cfg["thresholds"]
    g = th["low"] if tf in th["low_tfs"] else th["high"]
    if direction == "多":
        return fit >= g["long_fit"] and win >= g["long_win"]
    if direction == "空":
        return fit >= g["short_fit"] and win >= g["short_win"]
    return False


def dist_n(d) -> int:
    if not d:
        return 9
    d = str(d)
    if d == "t0":
        return 0
    try:
        return int(d.replace("t-", ""))
    except ValueError:
        return 9


def max_valid(tf: str, cfg) -> int:
    mv = cfg["thresholds"]["max_valid"]
    return int(mv.get(tf, mv.get("default", 3)))


def is_closed(status: str, n: int) -> bool:
    """收线未知 (A-share/HK books carry no close time) counts as closed from t-1 on."""
    return status == "已收线" or (status == "收线未知" and n >= 1)


# ------------------------------------------------------------------ symbols
def ticker_of(symbol: str) -> str:
    return symbol.split(":")[-1] if ":" in symbol else symbol


def base_ticker(symbol: str) -> str:
    t = ticker_of(symbol)
    for suf in ("USDT.P", "USDT", "USD"):
        if t.endswith(suf) and len(t) > len(suf):
            return t[: -len(suf)]
    return t


def underlying(symbol: str):
    """-> (ticker, kind). kind: stock | token | crypto | metal | fx | asia | future."""
    ex, _, t = symbol.partition(":")
    if not t:
        ex, t = "", symbol
    if ex in ("OKX", "BINANCE"):
        b = base_ticker(symbol).upper()
        if b in ("XAU", "XAG"):
            return b, "metal"
        if b in CRYPTO:
            return b, "crypto"
        return b, "token"
    if ex in ("CAPITALCOM", "FX", "FOREXCOM", "TVC"):
        if t.startswith("XAU"):
            return "XAU", "metal"
        if t.startswith("XAG"):
            return "XAG", "metal"
        return t, "fx"
    if ex in STOCK_EX:
        return t.upper(), "stock"
    if ex in ("SSE", "SZSE", "HKEX", "TSE", "KRX"):
        return f"{ex}:{t}", "asia"
    return symbol, "future"


def market_label(symbol: str, lang: str) -> str:
    ex = symbol.split(":")[0] if ":" in symbol else ""
    zh = {"SSE": "A股", "SZSE": "A股", "HKEX": "港股", "TSE": "日股", "KRX": "韩股",
          "OKX": "加密永续", "BINANCE": "加密", "CAPITALCOM": "外汇/贵金属"}
    en = {"SSE": "China A", "SZSE": "China A", "HKEX": "HK", "TSE": "Japan", "KRX": "Korea",
          "OKX": "crypto perp", "BINANCE": "crypto", "CAPITALCOM": "FX/metals"}
    m = (zh if lang == "zh" else en).get(ex)
    if m:
        return m
    if ex in STOCK_EX:
        return "美股" if lang == "zh" else "US"
    return ex or "-"


def yahoo_symbol(symbol: str):
    t, kind = underlying(symbol)
    if kind in ("stock", "token"):
        return t.replace(".", "-")
    if kind == "crypto":
        return f"{t}-USD"
    if kind == "metal":
        return {"XAU": "GC=F", "XAG": "SI=F"}[t]
    if kind == "asia":
        ex, code = t.split(":")
        return {"SSE": code + ".SS", "SZSE": code + ".SZ", "HKEX": code.zfill(4) + ".HK",
                "TSE": code + ".T", "KRX": code + ".KS"}.get(ex)
    return None


# ------------------------------------------------------------------ ADR22 (optional)
def _parse_yahoo(j, ysym):
    r = j["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    fetched = datetime.fromtimestamp(j.get("_fetched", time.time()), HKT).replace(tzinfo=None)
    span = 24 if ysym.endswith("-USD") else 6.5
    out = []
    for i, ts in enumerate(r.get("timestamp") or []):
        h, l, c = q["high"][i], q["low"][i], q["close"][i]
        if None in (h, l, c):
            continue
        st = datetime.fromtimestamp(ts, HKT).replace(tzinfo=None)
        close_ts = st + timedelta(hours=span)
        out.append({"d": st.strftime("%Y-%m-%d"), "h": h, "l": l, "c": c,
                    "complete": close_ts <= fetched})
    return out


def get_adr22(symbol: str, cache_dir: Path, allow_fetch=True, max_age_h=12):
    """Mean(high-low) of the last 22 completed daily bars; None if unavailable."""
    ysym = yahoo_symbol(symbol)
    if not ysym:
        return None, None
    cache_dir.mkdir(parents=True, exist_ok=True)
    p = cache_dir / ("yahoo_" + ysym.replace("=", "_").replace("^", "_") + ".json")
    j = None
    if p.exists() and time.time() - p.stat().st_mtime < max_age_h * 3600:
        try:
            j = json.loads(p.read_text())
        except Exception:
            j = None
    if j is None and allow_fetch:
        try:
            url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ysym)}"
                   "?range=3mo&interval=1d")
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                j = json.loads(resp.read())
            if not j.get("chart", {}).get("result"):
                j = None
            else:
                j["_fetched"] = time.time()
                p.write_text(json.dumps(j))
        except Exception:
            j = None
    if j is None:
        return None, ysym
    try:
        bs = [b for b in _parse_yahoo(j, ysym) if b["complete"]][-22:]
    except Exception:
        return None, ysym
    if len(bs) < 10:
        return None, ysym
    return sum(b["h"] - b["l"] for b in bs) / len(bs), ysym


def fmt_p(x):
    if x is None:
        return "—"
    x = float(x)
    if abs(x) >= 1000:
        return f"{x:,.1f}"
    if abs(x) >= 1:
        return f"{x:.2f}"
    return f"{x:.4g}"
