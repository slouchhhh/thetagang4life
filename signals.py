"""The "opinion" side of the tool: technicals, headline sentiment, and the econ calendar."""
from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ET = ZoneInfo("America/New_York")

# Longer timeframes get more say. A 1h chart flips back and forth all day,
# the weekly doesn't.
TF_WEIGHTS = {"1h": 0.15, "4h": 0.20, "1d": 0.30, "1w": 0.35}

EVENTS_FILE = Path(__file__).resolve().parent.parent / "events.csv"


def resample_ohlc(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    return df.resample(rule).agg(agg).dropna()


def analyze_timeframe(df: pd.DataFrame) -> dict:
    """Score one chart from -1 (bearish) to +1 (bullish).

    Half the score is trend (price vs the 20 and 50 EMA), 30% is which way MACD
    is pointing, 20% is RSI. Simple on purpose -- easy to read and easy to tweak.
    """
    c, h, l = df["Close"], df["High"], df["Low"]
    ema20 = c.ewm(span=20, adjust=False).mean()
    ema50 = c.ewm(span=50, adjust=False).mean()

    diff = c.diff()
    gain = diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-diff.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))

    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    hist = macd - macd.ewm(span=9, adjust=False).mean()

    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()

    px, e20, e50 = float(c.iloc[-1]), float(ema20.iloc[-1]), float(ema50.iloc[-1])
    r, mh = float(rsi.iloc[-1]), float(hist.iloc[-1])
    if px > e20 > e50:
        trend = 1.0
    elif px < e20 < e50:
        trend = -1.0
    else:
        trend = 0.5 * float(np.sign(px - e50))  # mixed signals, lean on the 50
    score = 0.5 * trend + 0.3 * float(np.sign(mh)) + 0.2 * float(np.clip((r - 50) / 25, -1, 1))
    return {"close": px, "ema20": e20, "ema50": e50, "rsi": r, "macd_hist": mh,
            "atr": float(atr.iloc[-1]), "trend": trend, "score": float(np.clip(score, -1, 1))}


def technical_bias(frames: dict) -> tuple[dict, float]:
    """Run every timeframe and blend them into one number. Skips any chart that's too short."""
    tech = {tf: analyze_timeframe(frames[tf]) for tf in TF_WEIGHTS if tf in frames and len(frames[tf]) > 30}
    if not tech:
        return {}, 0.0
    total_w = sum(TF_WEIGHTS[tf] for tf in tech)
    return tech, sum(TF_WEIGHTS[tf] * tech[tf]["score"] for tf in tech) / total_w


def score_headlines(headlines: list[str]) -> dict:
    """Average sentiment of the headlines, from -1 to +1.

    Uses VADER if it's installed. If not, falls back to a tiny word list so the
    tool still runs.
    """
    try:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
        sia = SentimentIntensityAnalyzer()
        scores = [sia.polarity_scores(t)["compound"] for t in headlines]
        engine = "VADER"
    except ImportError:
        pos = ["rally", "gain", "surge", "record", "beat", "rise", "soar", "optimism", "cool"]
        neg = ["fall", "drop", "plunge", "fear", "miss", "selloff", "slump", "worry", "hot", "crash"]
        scores = []
        for t in headlines:
            s = t.lower()
            p, n = sum(w in s for w in pos), sum(w in s for w in neg)
            scores.append(0.0 if p + n == 0 else (p - n) / (p + n))
        engine = "keyword"
    return {"sentiment": float(np.mean(scores)) if scores else 0.0, "engine": engine,
            "scored": list(zip(headlines, scores))}


def load_events(path: Path = EVENTS_FILE) -> list[dict]:
    """Read events.csv (date, time in ET, event name, vol_bump)."""
    if not Path(path).exists():
        return []
    out = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            when = dt.datetime.fromisoformat(f"{row['date']}T{row['time']}").replace(tzinfo=ET)
            out.append({"when": when, "event": row["event"], "vol_bump": float(row["vol_bump"])})
    return out


def events_between(start: dt.datetime, end: dt.datetime, events: list[dict] | None = None) -> list[dict]:
    events = load_events() if events is None else events
    return [e for e in events if start <= e["when"] <= end]
