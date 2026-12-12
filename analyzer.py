#!/usr/bin/env python3
"""Command-line version. Prefer clicking? Run `streamlit run app.py` for the GUI."""
from __future__ import annotations

import argparse
import sys
import warnings

warnings.filterwarnings("ignore", category=DeprecationWarning)

from spxspread import Params, analyze, load_market_context, make_provider  # noqa: E402
from spxspread.engine import MULTIPLIER  # noqa: E402


def bar(score, n=10):
    pos = int(round((score + 1) / 2 * n))
    return "[" + "#" * pos + "-" * (n - pos) + "]"


def money(x: float) -> str:
    v = int(round(x))
    return f"-${abs(v):,}" if v < 0 else f"${v:,}"


def label(score):
    return "bullish" if score > 0.25 else "bearish" if score < -0.25 else "neutral"


def print_report(r: dict) -> None:
    p, s, l = r["params"], r["short"], r["long"]
    line = "=" * 70
    print(line)
    print(f" SPX {p.kind.upper()} CREDIT SPREAD  {s['strike']:g}/{l['strike']:g}  "
          f"exp {r['expiry']} {r['settlement']}  ({r['dte']:.1f} DTE)")
    print(f" Data: {r['source']}{'' if r['realtime'] else ' (delayed)'}, {r['quality']}, "
          f"{r['n_clean']}/{r['n_raw']} quotes usable")
    print(line)
    print(f" SPX {r['spot']:,.2f}   options-implied {r['implied_spot']:,.2f}   forward {r['forward']:,.2f}"
          f"{'' if r['forward_from_parity'] else ' (est.)'}")
    vix = f"{r['vix']:.2f}" if r["vix"] else "n/a"
    print(f" ATM IV {r['atm_iv']:.1%}   VIX {vix}   rate {r['rate']:.2%}   "
          f"expected move ±{r['expected_move']:,.0f} pts")
    cushion = (r["implied_spot"] - s["strike"]) if p.kind == "put" else (s["strike"] - r["implied_spot"])
    print(f" Short strike is {cushion:+,.0f} pts from the index ({cushion / r['expected_move']:+.2f} SD)")
    print()
    print(" TRADE")
    print(f"   Credit       ${r['credit']:,.2f}  (${r['credit'] * MULTIPLIER:,.0f}/contract, {r['credit_source']})")
    print(f"   Max loss     ${r['max_loss']:,.2f}  (${r['max_loss'] * MULTIPLIER:,.0f}/contract)")
    print(f"   Breakeven    {r['breakeven']:,.2f}")
    if r["max_loss"] > 0:
        print(f"   Return/risk  {r['credit'] / r['max_loss']:.1%}")
    print()
    print(" GREEKS        short leg     long leg     spread (per contract)")
    print(f"   IV          {s['iv']:>8.1%}    {l['iv']:>8.1%}       ({s['iv_source']}/{l['iv_source']})")
    print(f"   Delta       {s['delta']:>8.3f}    {l['delta']:>8.3f}     {r['net']['delta']:>+9.2f}")
    print(f"   Gamma       {s['gamma']:>8.5f}    {l['gamma']:>8.5f}     {r['net']['gamma']:>+9.4f}")
    print(f"   Theta/day   {s['theta']:>8.2f}    {l['theta']:>8.2f}     {r['net']['theta']:>+9.2f}")
    print(f"   Vega/pt     {s['vega']:>8.2f}    {l['vega']:>8.2f}     {r['net']['vega']:>+9.2f}")
    print()
    if r["tech"]:
        print(" TECHNICALS    score       trend  RSI    MACD hist")
        for tf, t in r["tech"].items():
            tr = "up" if t["trend"] > 0.5 else "down" if t["trend"] < -0.5 else "mixed"
            print(f"   {tf:<4} {bar(t['score'])} {t['score']:+.2f}  {tr:<6} {t['rsi']:5.1f}  {t['macd_hist']:+8.2f}")
        print(f"   Weighted bias: {r['tech_bias']:+.2f} ({label(r['tech_bias'])})")
        print()
    news = r["news"]
    print(f" NEWS ({news['engine']} sentiment on {len(news['scored'])} headlines)")
    for h, sc in news["scored"][:6]:
        print(f"   {sc:+.2f}  {h[:70]}")
    print(f"   Average sentiment: {news['sentiment']:+.2f} ({label(news['sentiment'])})")
    print()
    print(" SCHEDULED EVENTS BEFORE EXPIRATION")
    if r["events"]:
        for e in r["events"]:
            print(f"   {e['when']:%a %b %d %H:%M} ET  {e['event']}")
        print(f"   -> adjusted view widens the distribution by {r['vol_mult'] - 1:.0%}")
    else:
        print("   none in events.csv")
    print()
    pr = r["probs"]
    print(" PROBABILITY             single-IV    market (skew)    adjusted")
    for key, name in (("pop", "Profit at expiry"), ("p_max_loss", "Max loss at expiry"),
                      ("p_touch", "Touch short strike")):
        print(f"   {name:<20} {pr['lognormal'][key]:>8.1%}      {pr['market'][key]:>8.1%}       {pr['adjusted'][key]:>8.1%}")
    ev = [money(pr[k]["ev"] * MULTIPLIER) for k in ("lognormal", "market", "adjusted")]
    print(f"   {'Expected value':<20} {ev[0]:>8}      {ev[1]:>8}       {ev[2]:>8}  per contract")
    print(f"   Combined bias {r['combined']:+.2f} ({label(r['combined'])}): {r['verdict']} for this spread")
    if r["notes"]:
        print()
        print(" DATA NOTES")
        for n in r["notes"]:
            print(f"   - {n}")
    print(line)
    print(" Estimates only. Not financial advice.")


def main():
    ap = argparse.ArgumentParser(description="Estimate probability of profit for an SPX credit spread.")
    ap.add_argument("--source", choices=["yahoo", "schwab", "tradier", "demo"], default="yahoo",
                    help="where option quotes come from (default yahoo; see BROKERS.md)")
    ap.add_argument("--demo", action="store_true", help="shortcut for --source demo")
    ap.add_argument("--type", dest="kind", choices=["put", "call"], default="put")
    ap.add_argument("--short", type=float, help="short strike (omit to auto-pick by delta)")
    ap.add_argument("--long", type=float, help="long strike (omit to use --width)")
    ap.add_argument("--width", type=float, default=25)
    ap.add_argument("--delta", type=float, default=0.16, help="target short delta when auto-picking")
    ap.add_argument("--expiry", help="YYYY-MM-DD (default: nearest 5+ days out)")
    ap.add_argument("--settlement", choices=["PM", "AM"], default="PM",
                    help="PM = SPXW weeklies (default), AM = standard monthly SPX")
    ap.add_argument("--credit", type=float, help="your actual credit per share")
    a = ap.parse_args()
    source = "demo" if a.demo else a.source

    try:
        provider = make_provider(source)
        market = load_market_context(source)
        result = analyze(Params(source=source, kind=a.kind, short=a.short, long=a.long, width=a.width,
                                delta=a.delta, expiry=a.expiry, settlement=a.settlement, credit=a.credit),
                         provider, market)
    except Exception as e:
        sys.exit(f"Error: {e}\n(Try --demo to check the tool works offline.)")
    print_report(result)


if __name__ == "__main__":
    main()
