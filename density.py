"""Turning an option chain into "where will SPX be at expiration?"

The idea: option prices across all strikes already tell you what probabilities
the market is pricing in. If you take the slope of put prices with respect to
strike, you get the probability SPX finishes below that strike
(Breeden-Litzenberger, 1978). So the plan is:

    clean up the quotes -> find the forward -> fit the vol smile -> get the distribution
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd

from .pricing import black_price, implied_vol


def clean_chain(chain: pd.DataFrame, max_quote_lag_hours: float = 2.0):
    """Throw out quotes that would mess up the smile fit.

    Returns (clean_df, quality, notes). "quality" is either "live quotes" or
    "last trades" -- the second one happens on nights/weekends when every bid
    and ask is zero and the only thing left is the last trade price.
    """
    df = chain.copy()
    df["mid"] = (df["bid"] + df["ask"]) / 2
    spread = df["ask"] - df["bid"]

    # need a real two-sided market, and the spread can't be crazy wide
    ok = (df["bid"] > 0) & (df["ask"] >= df["bid"]) & (df["mid"] >= 0.05)
    ok &= spread <= np.maximum(0.5 * df["mid"], 0.30)

    notes = []
    qt = df.get("quote_time")
    if qt is not None and qt.notna().any():
        # compare against the newest quote instead of the clock, so this still
        # behaves on weekends
        newest = qt.max()
        stale = qt.notna() & (qt < newest - pd.Timedelta(hours=max_quote_lag_hours))
        if (ok & stale).any():
            notes.append(f"Dropped {(ok & stale).sum()} stale quotes (> {max_quote_lag_hours:g}h older than the newest).")
        ok &= ~stale

    dropped = len(df) - int(ok.sum())
    if dropped:
        notes.append(f"Filtered {dropped} of {len(df)} contracts with missing, crossed or wide quotes.")

    clean = df[ok]
    quality = "live quotes"
    per_side = clean.groupby("type").size()
    if per_side.get("call", 0) < 5 or per_side.get("put", 0) < 5:
        df["mid"] = df["last"]
        clean = df[df["last"] >= 0.05]
        quality = "last trades"
        notes.append("Too few live quotes (market closed?). Using last trade prices, which may be stale.")

    # some sources list the same strike twice, so average those out
    clean = clean.groupby(["type", "strike"], as_index=False).agg(
        mid=("mid", "mean"), bid=("bid", "mean"), ask=("ask", "mean"))
    return clean, quality, notes


def atm_strike_guess(clean: pd.DataFrame) -> float:
    """Rough guess at where SPX is: the strike where the call and put cost about the same.

    Only used when the data source can't give us an index quote (Tradier's sandbox, for example).
    """
    calls = clean[clean["type"] == "call"].set_index("strike")["mid"]
    puts = clean[clean["type"] == "put"].set_index("strike")["mid"]
    common = calls.index.intersection(puts.index)
    if len(common) == 0:
        raise RuntimeError("No matching call/put quotes to infer the SPX level from.")
    return float((calls[common] - puts[common]).abs().idxmin())


def parity_forward(clean: pd.DataFrame, s_guess: float, r: float, T: float, q: float = 0.013):
    """SPX forward from put-call parity: F = K + e^(rT) * (C - P).

    I take the median over the ~8 strikes closest to the money since those have
    the tightest quotes. Returns (forward, worked). If there aren't enough matching
    pairs it falls back to spot * e^((r - q)T).
    """
    calls = clean[clean["type"] == "call"].set_index("strike")["mid"]
    puts = clean[clean["type"] == "put"].set_index("strike")["mid"]
    common = calls.index.intersection(puts.index)
    if len(common) >= 3:
        ks = sorted(common, key=lambda k: abs(k - s_guess))[:8]
        fs = [k + math.exp(r * T) * (calls[k] - puts[k]) for k in ks]
        return float(np.median(fs)), True
    return s_guess * math.exp((r - q) * T), False


@dataclass
class Smile:
    fn: Callable[[float], float]   # implied vol at log-moneyness k = ln(K/F)
    k: np.ndarray                  # the strikes we actually had quotes for
    iv: np.ndarray                 # and their implied vols
    fitted: bool                   # False if we had to fall back to a flat vol

    def __call__(self, k):
        return self.fn(k)


def build_smile(clean: pd.DataFrame, F: float, T: float, r: float, fallback_iv: float) -> Smile:
    """Fit implied vol as a smooth curve across strikes.

    Only uses out-of-the-money options (puts below the forward, calls above),
    because those are the ones that actually trade. It's a weighted polynomial
    fit -- nothing fancy, but SPX's smile is pretty well behaved over a few weeks.
    """
    otm = clean[((clean["type"] == "put") & (clean["strike"] < F)) |
                ((clean["type"] == "call") & (clean["strike"] >= F))]
    ks, ivs = [], []
    for row in otm.itertuples():
        iv = implied_vol(row.mid, F, row.strike, T, r, row.type)
        if 0.02 < iv < 3.0:
            ks.append(math.log(row.strike / F))
            ivs.append(iv)
    k, iv = np.array(ks), np.array(ivs)

    if len(k) < 4:
        flat = float(fallback_iv)
        return Smile(lambda x: np.full_like(np.asarray(x, float), flat) if np.ndim(x) else flat, k, iv, False)

    deg = 4 if len(k) >= 15 else 2
    w = np.exp(-np.abs(k) / 0.15) + 0.2  # trust strikes near the money the most
    coef = np.polyfit(k, iv, deg, w=w)
    kmin, kmax = float(k.min()), float(k.max())

    # Past the last quoted strike, keep going in a straight line from the edge.
    # Clamping it flat makes a kink, and the kink shows up as a fake spike in the
    # probability curve (found that one the hard way).
    dcoef = np.polyder(coef)
    lo_v, lo_s = np.polyval(coef, kmin), np.polyval(dcoef, kmin)
    hi_v, hi_s = np.polyval(coef, kmax), np.polyval(dcoef, kmax)

    def fn(x):
        x = np.asarray(x, float)
        out = np.where(x < kmin, lo_v + lo_s * (x - kmin),
                       np.where(x > kmax, hi_v + hi_s * (x - kmax), np.polyval(coef, x)))
        out = np.clip(out, 0.02, 3.0)
        return float(out) if out.ndim == 0 else out

    return Smile(fn, k, iv, True)


def risk_neutral_density(F: float, T: float, r: float, smile: Smile, n: int = 3001):
    """The market-implied distribution of SPX at expiration.

    Prices puts on a fine strike grid using the fitted smile, takes the
    derivative to get the CDF, then differences that into probabilities.
    Returns (prices, weights) and the weights add up to 1.
    """
    sd = max(float(smile(0.0)) * math.sqrt(T), 0.005)
    k = np.linspace(-10 * sd, 7 * sd, n)  # more room on the downside, that's where the tail is
    K = F * np.exp(k)
    vols = np.asarray(smile(k), float)
    P = np.array([black_price(F, Ki, T, vi, r, "put") for Ki, vi in zip(K, vols)])

    cdf = math.exp(r * T) * np.gradient(P, K)
    cdf = np.maximum.accumulate(np.clip(cdf, 0.0, 1.0))  # a CDF can't go down
    cdf = (cdf - cdf[0]) / max(cdf[-1] - cdf[0], 1e-12)
    w = np.diff(cdf)

    # a little smoothing to iron out wiggles from the polynomial fit
    kernel = np.exp(-0.5 * (np.arange(-30, 31) / 10.0) ** 2)
    w = np.convolve(w, kernel / kernel.sum(), mode="same")
    return 0.5 * (K[1:] + K[:-1]), w / w.sum()


def lognormal_density(F: float, T: float, sigma: float, n: int = 4001):
    """The textbook bell curve with one vol. Only kept around for comparison."""
    z = np.linspace(-8, 8, n)
    w = np.exp(-0.5 * z ** 2)
    sd = sigma * math.sqrt(T)
    return F * np.exp(-0.5 * sd * sd + sd * z), w / w.sum()


def transform(ST, w, F, vol_mult=1.0, shift=0.0):
    """Stretch a distribution around the forward (vol_mult) and/or slide it (shift, in log terms)."""
    return F * np.exp(np.log(ST / F) * vol_mult + shift), w


def spread_payoff(ST, kind, short_k, long_k, credit):
    """What the spread is worth per share at expiration, credit included."""
    if kind == "put":
        return credit - np.maximum(short_k - ST, 0) + np.maximum(long_k - ST, 0)
    return credit - np.maximum(ST - short_k, 0) + np.maximum(ST - long_k, 0)


def spread_stats(ST, w, kind, short_k, long_k, credit) -> dict:
    pnl = spread_payoff(ST, kind, short_k, long_k, credit)
    width = abs(short_k - long_k)
    itm = (ST < short_k) if kind == "put" else (ST > short_k)
    p_itm = float(w[itm].sum())
    return {"pop": float(w[pnl > 0].sum()),
            "ev": float((w * pnl).sum()),
            "p_max_loss": float(w[pnl <= credit - width + 1e-9].sum()),
            "p_itm_short": p_itm,
            # trader's rule of thumb: odds of touching a strike ~ 2x odds of finishing past it
            "p_touch": min(1.0, 2 * p_itm)}
