"""Tests. Everything runs offline, so you can run `pytest -q` anywhere."""
import datetime as dt
import math

import numpy as np
import pandas as pd
import pytest

from spxspread import Params, analyze, load_market_context, make_provider
from spxspread import density as D
from spxspread.engine import settlement_time
from spxspread.pricing import black_price, implied_vol, leg_greeks
from spxspread.providers import DemoProvider, parse_schwab_chain, parse_tradier_chain
from spxspread.signals import ET, events_between, load_events


# pricing
@pytest.mark.parametrize("kind", ["call", "put"])
def test_implied_vol_round_trip(kind):
    F, K, T, r = 6000, 5800, 14 / 365, 0.04
    price = black_price(F, K, T, 0.18, r, kind)
    assert implied_vol(price, F, K, T, r, kind) == pytest.approx(0.18, abs=1e-6)


def test_implied_vol_rejects_impossible_price():
    assert math.isnan(implied_vol(0.0, 6000, 5800, 0.05, 0.04, "put"))
    assert math.isnan(implied_vol(10_000, 6000, 5800, 0.05, 0.04, "put"))


def test_put_delta_is_negative_and_gamma_positive():
    g = leg_greeks(6000, 6010, 5900, 10 / 365, 0.15, 0.04, "put")
    assert -1 < g["delta"] < 0 and g["gamma"] > 0 and g["theta"] < 0 and g["vega"] > 0


# density
def _flat_chain(F=6000.0, T=14 / 365, r=0.04, iv=0.16):
    rows = []
    for K in np.arange(5000, 7000, 5.0):
        for kind in ("call", "put"):
            p = black_price(F, K, T, iv, r, kind)
            rows.append({"type": kind, "strike": K, "bid": max(p - 0.05, 0), "ask": p + 0.05,
                         "last": p, "root": "SPXW", "settlement": "PM", "quote_time": pd.NaT})
    return pd.DataFrame(rows)


def test_forward_from_put_call_parity():
    clean, _, _ = D.clean_chain(_flat_chain())
    F, ok = D.parity_forward(clean, 5990, 0.04, 14 / 365)
    assert ok and F == pytest.approx(6000, abs=0.5)


def test_density_matches_lognormal_without_skew():
    F, T, r = 6000.0, 14 / 365, 0.04
    clean, _, _ = D.clean_chain(_flat_chain(F, T, r))
    smile = D.build_smile(clean, F, T, r, 0.16)
    rn = D.spread_stats(*D.risk_neutral_density(F, T, r, smile), "put", 5800, 5775, 3.0)
    ln = D.spread_stats(*D.lognormal_density(F, T, 0.16), "put", 5800, 5775, 3.0)
    assert rn["pop"] == pytest.approx(ln["pop"], abs=0.01)


def test_density_sums_to_one_and_mean_is_forward():
    pr = DemoProvider()
    r = analyze(Params(source="demo"), pr, load_market_context("demo"))
    ST, w = r["dist"]["market"]
    assert w.sum() == pytest.approx(1.0)
    assert (ST * w).sum() == pytest.approx(r["forward"], rel=0.001)


def test_closed_market_falls_back_to_last_trades():
    chain = _flat_chain()
    chain[["bid", "ask"]] = 0.0
    clean, quality, notes = D.clean_chain(chain)
    assert quality == "last trades" and len(clean) > 50 and notes


def test_stale_quotes_are_dropped():
    chain = _flat_chain()
    now = pd.Timestamp("2026-12-11 20:00", tz="UTC")
    chain["quote_time"] = now
    chain.loc[chain.index[:20], "quote_time"] = now - pd.Timedelta(hours=5)
    _, _, notes = D.clean_chain(chain)
    assert any("stale" in n for n in notes)


# settlement & events
def test_settlement_times():
    assert settlement_time("2027-01-15", "AM").hour == 9
    assert settlement_time("2027-01-15", "PM").hour == 16


def test_calendar_finds_events_before_expiration():
    events = load_events()
    assert len(events) >= 30
    start = dt.datetime(2027, 1, 4, 9, 0, tzinfo=ET)
    found = events_between(start, dt.datetime(2027, 1, 15, 16, 0, tzinfo=ET), events)
    assert {e["event"] for e in found} == {"Jobs report", "CPI report"}


# broker parsers
def test_parse_schwab_chain():
    data = {"putExpDateMap": {"2026-12-19:7": {"5800.0": [{
        "putCall": "PUT", "strikePrice": 5800.0, "bid": 9.8, "ask": 10.2, "last": 10.0,
        "optionRoot": "SPXW", "settlementType": "P", "quoteTimeInLong": 1765573200000}]}},
        "callExpDateMap": {"2026-12-19:7": {"6000.0": [{
            "putCall": "CALL", "strikePrice": 6000.0, "bid": 20.0, "ask": 20.6, "last": 20.3,
            "optionRoot": "SPX", "settlementType": "A", "quoteTimeInLong": 1765573200000}]}}}
    df = parse_schwab_chain(data)
    assert len(df) == 2
    put = df[df.type == "put"].iloc[0]
    call = df[df.type == "call"].iloc[0]
    assert put.settlement == "PM" and call.settlement == "AM" and put.bid == 9.8
    assert pd.notna(put.quote_time)


def test_parse_tradier_chain():
    data = {"options": {"option": [
        {"symbol": "SPXW261219P05800000", "option_type": "put", "strike": 5800, "bid": 9.8,
         "ask": 10.2, "last": 10.0, "root_symbol": "SPXW", "bid_date": 1765573200000, "ask_date": 1765573201000},
        {"symbol": "SPX261219C06000000", "option_type": "call", "strike": 6000, "bid": 20.0,
         "ask": 20.6, "last": None, "root_symbol": "SPX", "bid_date": 0, "ask_date": 0}]}}
    df = parse_tradier_chain(data)
    assert list(df.settlement) == ["PM", "AM"] and df["last"].iloc[1] == 0
    assert parse_tradier_chain({"options": None}).empty


# end to end
@pytest.mark.parametrize("kind", ["put", "call"])
def test_demo_end_to_end(kind):
    r = analyze(Params(source="demo", kind=kind), make_provider("demo"), load_market_context("demo"))
    assert 0.5 < r["probs"]["market"]["pop"] < 1.0
    assert r["credit"] > 0 and r["max_loss"] > 0
    # sanity check on the math: a fairly priced spread should be worth ~$0 on average
    assert abs(r["probs"]["market"]["ev"]) < 0.1


def test_missing_index_quote_is_inferred_from_chain():
    class NoSpot(DemoProvider):
        def spot(self):
            raise RuntimeError("sandbox has no index data")
    r = analyze(Params(source="demo"), NoSpot(), load_market_context("demo"))
    assert abs(r["forward"] - r["implied_spot"]) < 50 and any("inferred" in n for n in r["notes"])
