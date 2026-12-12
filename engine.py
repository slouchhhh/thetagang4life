"""The main analysis. Both the command line and the GUI call analyze() in here."""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import density as D
from .pricing import implied_vol, leg_greeks
from .signals import ET, events_between, score_headlines, technical_bias

MULTIPLIER = 100
DEFAULT_RATE = 0.042
DIV_YIELD = 0.013     # only used as a backup if put-call parity doesn't work out
TILT = 0.20           # the most the bias can slide the distribution, in standard deviations
MAX_EVENT_BUMP = 0.20 # cap on how much scheduled events can widen it


@dataclass
class Params:
    source: str = "demo"          # demo | yahoo | schwab | tradier
    kind: str = "put"             # put (bull put spread) | call (bear call spread)
    short: float | None = None    # None = auto-pick by delta
    long: float | None = None
    width: float = 25
    delta: float = 0.16
    expiry: str | None = None     # YYYY-MM-DD, None = nearest 5+ days out
    settlement: str = "PM"        # PM = SPXW (weekly), AM = SPX (monthly)
    credit: float | None = None   # per share, None = use mid prices


def settlement_time(expiry: str, settlement: str) -> dt.datetime:
    """Monthly SPX settles off the morning's opening prints, SPXW at the 4pm close.

    Easy to overlook, but on a spread a few days out that's 6.5 hours of difference.
    """
    hour, minute = (9, 30) if settlement == "AM" else (16, 0)
    return dt.datetime.fromisoformat(expiry).replace(hour=hour, minute=minute, tzinfo=ET)


def pick_expiry(expirations: list[str], wanted: str | None, min_days: int = 5):
    exps = sorted(expirations)
    if not exps:
        raise RuntimeError("The data source returned no SPX expirations.")
    if wanted is None:
        today = dt.date.today()
        return next((e for e in exps if (dt.date.fromisoformat(e) - today).days >= min_days), exps[-1]), None
    if wanted in exps:
        return wanted, None
    later = [e for e in exps if e >= wanted]
    new = later[0] if later else exps[-1]
    return new, f"{wanted} is not a listed expiration; using {new}."


def _nearest(values, x):
    values = np.asarray(sorted(set(values)), float)
    return float(values[np.abs(values - x).argmin()])


def analyze(p: Params, provider, market: dict, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(ET)
    notes = list(market.get("warnings", []))

    # pick the expiration and grab the chain
    expiry, msg = pick_expiry(provider.expirations(), p.expiry)
    if msg:
        notes.append(msg)
    raw = provider.chain(expiry)
    if raw.empty:
        raise RuntimeError(f"No option quotes returned for {expiry}.")
    available = sorted(raw["settlement"].unique())
    settlement = p.settlement if p.settlement in available else available[-1]
    if settlement != p.settlement:
        notes.append(f"No {p.settlement}-settled options on {expiry}; using {settlement}-settled.")
    raw = raw[raw["settlement"] == settlement]
    exp_time = settlement_time(expiry, settlement)
    T = max((exp_time - now).total_seconds() / (365 * 86400), 1 / (365 * 24))

    # clean quotes, figure out where SPX is and the forward
    r = market.get("rate") or DEFAULT_RATE
    vix = market.get("vix")
    clean, quality, qnotes = D.clean_chain(raw)
    notes += qnotes
    try:
        spot = float(provider.spot())
    except Exception:
        spot = None
    if not spot or not math.isfinite(spot):
        spot = D.atm_strike_guess(clean)
        notes.append("No index quote from the data source; SPX level inferred from the option chain.")
    F, from_parity = D.parity_forward(clean, spot, r, T, DIV_YIELD)
    if not from_parity:
        notes.append("Not enough matching call/put quotes for put-call parity; forward estimated from spot.")
    S = F * math.exp(-(r - DIV_YIELD) * T)  # index level as implied by the options

    # vol smile, strikes and Greeks
    fallback_iv = (vix or 16.0) / 100
    smile = D.build_smile(clean, F, T, r, fallback_iv)
    if not smile.fitted:
        notes.append("Could not fit a volatility smile; using a flat VIX-based vol.")
    mids = clean.set_index(["type", "strike"])["mid"]
    strikes = raw.loc[raw["type"] == p.kind, "strike"]

    def leg(K):
        mid = mids.get((p.kind, K))
        iv = implied_vol(mid, F, K, T, r, p.kind) if mid else float("nan")
        src = "quote"
        if not (0.02 < iv < 3.0):
            iv, src = float(smile(math.log(K / F))), "smile"
        g = leg_greeks(S, F, K, T, iv, r, p.kind)
        return {"strike": K, "mid": float(mid) if mid else g["price"], "iv_source": src, **g}

    if p.short is None:
        otm = strikes[(strikes < F) if p.kind == "put" else (strikes > F)]
        if otm.empty:
            raise RuntimeError("No out-of-the-money strikes found.")
        short_k = min(otm, key=lambda K: abs(abs(leg_greeks(
            S, F, K, T, float(smile(math.log(K / F))), r, p.kind)["delta"]) - p.delta))
        long_target = short_k - p.width if p.kind == "put" else short_k + p.width
    else:
        short_k = _nearest(strikes, p.short)
        long_target = p.long if p.long is not None else (
            p.short - p.width if p.kind == "put" else p.short + p.width)
    long_k = _nearest(strikes, long_target)
    if (p.kind == "put" and long_k >= short_k) or (p.kind == "call" and long_k <= short_k):
        raise ValueError("For a put spread the long strike must be below the short; for a call spread, above.")

    s, l = leg(float(short_k)), leg(float(long_k))
    width = abs(s["strike"] - l["strike"])
    credit = p.credit if p.credit else s["mid"] - l["mid"]
    credit_src = "your fill" if p.credit else "mid prices"
    if credit <= 0:
        credit, credit_src = s["price"] - l["price"], "model prices"
    max_loss = width - credit
    breakeven = s["strike"] - credit if p.kind == "put" else s["strike"] + credit
    net = {k: (l[k] - s[k]) * MULTIPLIER for k in ("delta", "gamma", "theta", "vega")}

    # technicals, news and the calendar
    tech, tech_bias = technical_bias(market.get("frames") or {})
    news = score_headlines(market.get("headlines") or [])
    combined = float(np.clip(0.7 * tech_bias + 0.3 * news["sentiment"], -1, 1))
    events = events_between(now, exp_time)
    vol_mult = 1 + min(MAX_EVENT_BUMP, sum(e["vol_bump"] for e in events))

    # the three distributions: textbook, market, and market + my adjustments
    atm_sd = float(smile(0.0)) * math.sqrt(T)
    ln_ST, ln_w = D.lognormal_density(F, T, s["iv"])
    rn_ST, rn_w = D.risk_neutral_density(F, T, r, smile)
    adj_ST, adj_w = D.transform(rn_ST, rn_w, F, vol_mult, TILT * combined * atm_sd)
    args = (p.kind, s["strike"], l["strike"], credit)
    probs = {"lognormal": D.spread_stats(ln_ST, ln_w, *args),
             "market": D.spread_stats(rn_ST, rn_w, *args),
             "adjusted": D.spread_stats(adj_ST, adj_w, *args)}

    if abs(combined) <= 0.05:
        verdict = "neutral"
    else:
        verdict = "supports" if (combined > 0) == (p.kind == "put") else "works against"

    return {
        "params": p, "source": provider.name, "realtime": provider.realtime, "quality": quality,
        "expiry": expiry, "settlement": settlement, "exp_time": exp_time, "dte": T * 365,
        "spot": spot, "forward": F, "implied_spot": S, "forward_from_parity": from_parity,
        "rate": r, "vix": vix, "atm_iv": float(smile(0.0)), "expected_move": S * atm_sd,
        "short": s, "long": l, "width": width, "credit": credit, "credit_source": credit_src,
        "max_loss": max_loss, "breakeven": breakeven, "net": net,
        "tech": tech, "tech_bias": tech_bias, "news": news, "events": events,
        "vol_mult": vol_mult, "combined": combined, "verdict": verdict, "probs": probs,
        "smile": smile, "dist": {"market": (rn_ST, rn_w), "adjusted": (adj_ST, adj_w)},
        "n_clean": len(clean), "n_raw": len(raw), "notes": notes,
    }
