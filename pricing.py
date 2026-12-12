"""Option pricing helpers.

Everything here prices off the forward (Black-76) instead of spot + a guessed
dividend yield. SPX options are European, so this is the cleanest way to do it,
and it means I don't have to hardcode the S&P's dividend yield anywhere.
"""
from __future__ import annotations

import math

DAY = 1.0 / 365.0


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def black_price(F: float, K: float, T: float, sigma: float, r: float, kind: str) -> float:
    df = math.exp(-r * max(T, 0.0))
    # at (or past) expiration it's just intrinsic value
    if T <= 1e-8 or sigma <= 1e-6:
        return df * (max(F - K, 0.0) if kind == "call" else max(K - F, 0.0))
    sd = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if kind == "call":
        return df * (F * norm_cdf(d1) - K * norm_cdf(d2))
    return df * (K * norm_cdf(-d2) - F * norm_cdf(-d1))


def implied_vol(price: float, F: float, K: float, T: float, r: float, kind: str,
                lo: float = 0.005, hi: float = 5.0) -> float:
    """Back out implied vol with plain bisection.

    Bisection is slower than Newton's method but it never blows up on deep OTM
    options, which matters a lot more here than speed. Returns NaN if the price
    doesn't make sense (below intrinsic, or absurdly high).
    """
    if not (price > 0 and T > 0):
        return float("nan")
    df = math.exp(-r * T)
    intrinsic = df * (max(F - K, 0.0) if kind == "call" else max(K - F, 0.0))
    if price <= intrinsic + 1e-6 or price >= black_price(F, K, T, hi, r, kind):
        return float("nan")
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if black_price(F, K, T, mid, r, kind) > price:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)


def leg_greeks(S: float, F: float, K: float, T: float, sigma: float, r: float, kind: str) -> dict:
    """Price + Greeks for a single option.

    Delta and gamma are converted to be per point of the actual index (not the
    forward), since that's what you see on a broker screen. Theta and vega are
    done by just repricing: one day less, or one vol point more.
    """
    T = max(T, 1e-6)
    sd = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sd * sd) / sd
    df = math.exp(-r * T)
    scale = F / S
    price = black_price(F, K, T, sigma, r, kind)
    delta = (df * norm_cdf(d1) if kind == "call" else -df * norm_cdf(-d1)) * scale
    gamma = df * norm_pdf(d1) / (F * sd) * scale ** 2
    theta = black_price(F, K, max(T - DAY, 0.0), sigma, r, kind) - price
    vega = black_price(F, K, T, sigma + 0.01, r, kind) - price
    return {"price": price, "delta": delta, "gamma": gamma, "theta": theta, "vega": vega, "iv": sigma}
