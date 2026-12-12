"""Where the data comes from.

Each option source (Yahoo, Schwab, Tradier, demo) hands back the chain as a
DataFrame with the same columns, so the rest of the code doesn't care which
one you picked:

    type        "call" or "put"
    strike      float
    bid, ask    float (0 if there's no quote)
    last        last trade price
    root        "SPX" (monthly, AM-settled) or "SPXW" (weeklies/dailies, PM-settled)
    settlement  "AM" or "PM"
    quote_time  when the quote was taken (UTC), or NaT if the source doesn't say

Candles, VIX, the T-bill rate and headlines always come from Yahoo no matter
which broker you use. Hourly-and-up technicals don't need real-time data.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import re

import numpy as np
import pandas as pd

from .pricing import black_price
from .signals import ET, resample_ohlc

COLUMNS = ["type", "strike", "bid", "ask", "last", "root", "settlement", "quote_time"]


def _load_dotenv():
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass


def _settlement_for(root: str) -> str:
    return "AM" if root.strip().upper() == "SPX" else "PM"


def _ms_to_ts(ms):
    try:
        return pd.Timestamp(int(ms), unit="ms", tz="UTC") if ms else pd.NaT
    except (TypeError, ValueError):
        return pd.NaT


# Yahoo
class YahooProvider:
    name = "Yahoo Finance"
    realtime = False

    def __init__(self):
        import yfinance as yf
        self.yf = yf
        self.t = yf.Ticker("^SPX")

    def spot(self) -> float:
        return float(self.yf.Ticker("^GSPC").history(period="5d", interval="1h")["Close"].iloc[-1])

    def expirations(self) -> list[str]:
        return list(self.t.options)

    def chain(self, expiry: str) -> pd.DataFrame:
        oc = self.t.option_chain(expiry)
        rows = []
        for kind, df in (("call", oc.calls), ("put", oc.puts)):
            for r in df.itertuples():
                m = re.match(r"^([A-Z]+)\d{6}[CP]", str(r.contractSymbol))
                root = m.group(1) if m else "SPXW"
                rows.append({"type": kind, "strike": float(r.strike),
                             "bid": float(r.bid or 0), "ask": float(r.ask or 0),
                             "last": float(r.lastPrice or 0), "root": root,
                             "settlement": _settlement_for(root),
                             "quote_time": pd.NaT})  # Yahoo only has the last *trade* time, not the quote time
        return pd.DataFrame(rows, columns=COLUMNS)


# Schwab
class SchwabProvider:
    """Real-time quotes if you have a Schwab account. Setup steps are in BROKERS.md."""
    name = "Schwab"
    realtime = True

    def __init__(self):
        _load_dotenv()
        from schwab import auth
        missing = [k for k in ("SCHWAB_API_KEY", "SCHWAB_APP_SECRET") if not os.getenv(k)]
        if missing:
            raise RuntimeError(f"Missing {', '.join(missing)} in your .env file. See BROKERS.md.")
        self.client = auth.easy_client(
            api_key=os.environ["SCHWAB_API_KEY"],
            app_secret=os.environ["SCHWAB_APP_SECRET"],
            callback_url=os.getenv("SCHWAB_CALLBACK_URL", "https://127.0.0.1:8182"),
            token_path=os.getenv("SCHWAB_TOKEN_PATH", "schwab_token.json"),
        )

    def spot(self) -> float:
        resp = self.client.get_quote("$SPX")
        resp.raise_for_status()
        return float(resp.json()["$SPX"]["quote"]["lastPrice"])

    def expirations(self) -> list[str]:
        resp = self.client.get_option_expiration_chain("$SPX")
        resp.raise_for_status()
        return sorted({e["expirationDate"][:10] for e in resp.json().get("expirationList", [])})

    def chain(self, expiry: str) -> pd.DataFrame:
        day = dt.date.fromisoformat(expiry)
        resp = self.client.get_option_chain("$SPX", from_date=day, to_date=day)
        resp.raise_for_status()
        return parse_schwab_chain(resp.json())


def parse_schwab_chain(data: dict) -> pd.DataFrame:
    rows = []
    for key, kind in (("callExpDateMap", "call"), ("putExpDateMap", "put")):
        for strikes in data.get(key, {}).values():
            for contracts in strikes.values():
                for c in contracts:
                    root = c.get("optionRoot") or "SPXW"
                    st = c.get("settlementType")
                    rows.append({"type": kind, "strike": float(c["strikePrice"]),
                                 "bid": float(c.get("bid") or 0), "ask": float(c.get("ask") or 0),
                                 "last": float(c.get("last") or 0), "root": root,
                                 "settlement": {"A": "AM", "P": "PM"}.get(st, _settlement_for(root)),
                                 "quote_time": _ms_to_ts(c.get("quoteTimeInLong"))})
    return pd.DataFrame(rows, columns=COLUMNS)


# Tradier
class TradierProvider:
    """Real-time option quotes if you have a Tradier account. Setup steps are in BROKERS.md."""
    name = "Tradier"
    realtime = True

    def __init__(self):
        _load_dotenv()
        import requests
        token = os.getenv("TRADIER_TOKEN")
        if not token:
            raise RuntimeError("Missing TRADIER_TOKEN in your .env file. See BROKERS.md.")
        sandbox = os.getenv("TRADIER_SANDBOX", "false").lower() in ("1", "true", "yes")
        self.realtime = not sandbox
        self.base = "https://sandbox.tradier.com/v1" if sandbox else "https://api.tradier.com/v1"
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})

    def _get(self, path, **params):
        resp = self.s.get(self.base + path, params=params, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def spot(self) -> float:
        q = self._get("/markets/quotes", symbols="SPX")["quotes"]["quote"]
        q = q[0] if isinstance(q, list) else q
        return float(q.get("last") or q.get("close") or q.get("prevclose"))

    def expirations(self) -> list[str]:
        dates = (self._get("/markets/options/expirations", symbol="SPX", includeAllRoots="true")
                 .get("expirations") or {}).get("date", [])
        return [dates] if isinstance(dates, str) else list(dates)

    def chain(self, expiry: str) -> pd.DataFrame:
        return parse_tradier_chain(self._get("/markets/options/chains", symbol="SPX", expiration=expiry))


def parse_tradier_chain(data: dict) -> pd.DataFrame:
    opts = ((data or {}).get("options") or {}).get("option") or []
    opts = [opts] if isinstance(opts, dict) else opts
    rows = []
    for o in opts:
        root = o.get("root_symbol") or "SPXW"
        qt = max(o.get("bid_date") or 0, o.get("ask_date") or 0)
        rows.append({"type": o["option_type"], "strike": float(o["strike"]),
                     "bid": float(o.get("bid") or 0), "ask": float(o.get("ask") or 0),
                     "last": float(o.get("last") or 0), "root": root,
                     "settlement": _settlement_for(root), "quote_time": _ms_to_ts(qt)})
    return pd.DataFrame(rows, columns=COLUMNS)


# Demo
class DemoProvider:
    """Fake but realistic SPX market (with put skew) so you can try the tool offline."""
    name = "Demo (synthetic)"
    realtime = True

    def __init__(self, seed: int = 7):
        self.frames = demo_frames(seed)
        self._spot = float(self.frames["1h"]["Close"].iloc[-1])

    def spot(self) -> float:
        return self._spot

    def expirations(self) -> list[str]:
        today = dt.date.today()
        return [(today + dt.timedelta(days=d)).isoformat() for d in (3, 7, 14, 30, 45)]

    def chain(self, expiry: str) -> pd.DataFrame:
        S, r, q = self._spot, 0.042, 0.013
        exp = dt.datetime.fromisoformat(expiry).replace(hour=16, tzinfo=ET)
        T = max((exp - dt.datetime.now(ET)).total_seconds() / (365 * 86400), 1 / 365)
        F = S * math.exp((r - q) * T)
        now = pd.Timestamp.now(tz="UTC")
        rows = []
        for K in np.arange(round(S * 0.80 / 5) * 5, S * 1.12, 5.0):
            k = math.log(K / F)
            iv = 0.135 - 0.45 * k + 1.2 * k * k  # downside puts pricier, like real SPX
            for kind in ("call", "put"):
                p = black_price(F, K, T, iv, r, kind)
                half = max(0.05, 0.02 * p)
                rows.append({"type": kind, "strike": float(K), "bid": max(p - half, 0.0) if p > 0.1 else 0.0,
                             "ask": p + half, "last": p, "root": "SPXW", "settlement": "PM",
                             "quote_time": now})
        return pd.DataFrame(rows, columns=COLUMNS)


def demo_frames(seed: int = 7) -> dict:
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=1000)
    idx = pd.DatetimeIndex([d + pd.Timedelta(hours=h) for d in days for h in range(10, 17)])
    close = 6000 * np.exp(np.cumsum(rng.normal(0.00006, 0.0035, len(idx))))
    noise = np.abs(rng.normal(0, 0.0015, len(idx)))
    h1 = pd.DataFrame({"Open": np.r_[close[0], close[:-1]], "Close": close,
                       "High": close * (1 + noise), "Low": close * (1 - noise)}, index=idx)
    return {"1h": h1.iloc[-420:], "4h": resample_ohlc(h1.iloc[-420:], "4h"),
            "1d": resample_ohlc(h1, "1D").iloc[-252:], "1w": resample_ohlc(h1, "W")}


DEMO_HEADLINES = [
    "Stocks edge higher as traders await Fed rate decision next week",
    "S&P 500 notches record close led by tech gains",
    "Hotter-than-expected CPI print raises inflation worries",
    "Investors weigh mixed earnings from retailers",
    "Treasury yields slip as jobs report shows cooling labor market",
]

PROVIDERS = {"demo": DemoProvider, "yahoo": YahooProvider, "schwab": SchwabProvider, "tradier": TradierProvider}


def make_provider(source: str):
    try:
        return PROVIDERS[source]()
    except KeyError:
        raise ValueError(f"Unknown data source '{source}'. Choose from {', '.join(PROVIDERS)}.")


# market context
def load_market_context(source: str) -> dict:
    """Grab candles, VIX, the T-bill rate and headlines.

    Each piece is wrapped separately so one failure (say, the news feed) doesn't
    take down the whole analysis -- it just shows up as a warning.
    """
    if source == "demo":
        return {"frames": DemoProvider().frames, "vix": 15.5, "rate": 0.042,
                "headlines": DEMO_HEADLINES, "warnings": []}
    ctx = {"frames": {}, "vix": None, "rate": None, "headlines": [], "warnings": []}
    try:
        import yfinance as yf
    except ImportError:
        ctx["warnings"].append("yfinance is not installed: no candles, VIX, rate or news.")
        return ctx
    try:
        idx = yf.Ticker("^GSPC")
        h1 = idx.history(period="60d", interval="1h")
        ctx["frames"] = {"1h": h1, "4h": resample_ohlc(h1, "4h"),
                         "1d": idx.history(period="1y", interval="1d"),
                         "1w": idx.history(period="5y", interval="1wk")}
    except Exception as e:
        ctx["warnings"].append(f"Could not load price history ({type(e).__name__}); technicals skipped.")
    try:
        ctx["vix"] = float(yf.Ticker("^VIX").history(period="5d")["Close"].iloc[-1])
    except Exception:
        ctx["warnings"].append("Could not load VIX.")
    try:
        irx = float(yf.Ticker("^IRX").history(period="5d")["Close"].iloc[-1])  # 13-week T-bill yield, in %
        ctx["rate"] = math.log(1 + irx / 100)
    except Exception:
        ctx["warnings"].append("Could not load the T-bill rate; using 4.2%.")
    try:
        for sym in ("^GSPC", "SPY"):
            for item in (yf.Ticker(sym).news or []):
                title = item.get("title") or (item.get("content") or {}).get("title")
                if title and title not in ctx["headlines"]:
                    ctx["headlines"].append(title)
        ctx["headlines"] = ctx["headlines"][:20]
    except Exception:
        ctx["warnings"].append("Could not load news headlines.")
    return ctx
