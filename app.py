"""Browser GUI built with Streamlit. Start it with:  streamlit run app.py"""
from __future__ import annotations

import datetime as dt
import warnings

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

warnings.filterwarnings("ignore", category=DeprecationWarning)

from spxspread import Params, analyze, load_market_context, make_provider  # noqa: E402
from spxspread.density import spread_payoff  # noqa: E402
from spxspread.engine import MULTIPLIER  # noqa: E402

st.set_page_config(page_title="SPX Credit Spread Analyzer", layout="wide")

def money(x: float) -> str:
    v = int(round(x))
    return f"-${abs(v):,}" if v < 0 else f"${v:,}"


SOURCES = {"Demo (offline)": "demo", "Yahoo Finance (delayed)": "yahoo",
           "Schwab (real-time)": "schwab", "Tradier (real-time)": "tradier"}


@st.cache_resource(show_spinner=False)
def get_provider(source: str):
    return make_provider(source)


@st.cache_data(ttl=300, show_spinner=False)
def get_market(source: str):
    return load_market_context(source)


@st.cache_data(ttl=300, show_spinner=False)
def get_expirations(source: str):
    return sorted(get_provider(source).expirations())


# sidebar
with st.sidebar:
    st.header("Spread")
    source_label = st.selectbox("Data source", list(SOURCES))
    source = SOURCES[source_label]
    kind_label = st.radio("Type", ["Bull put spread", "Bear call spread"], horizontal=True)
    kind = "put" if kind_label.startswith("Bull") else "call"

    try:
        exps = get_expirations(source)
    except Exception as e:
        st.error(f"Could not connect to {source_label}: {e}")
        st.caption("See BROKERS.md for setup, or pick Demo.")
        st.stop()
    today = dt.date.today()
    future = [e for e in exps if dt.date.fromisoformat(e) >= today] or exps
    default = next((i for i, e in enumerate(future) if (dt.date.fromisoformat(e) - today).days >= 5), 0)
    expiry = st.selectbox("Expiration", future, index=default)
    settlement = st.radio("Settlement", ["PM", "AM"], horizontal=True,
                          help="PM = SPXW weeklies, settle at the 4pm close. "
                               "AM = standard monthly SPX, settle off the next morning's open.")

    mode = st.radio("Strikes", ["Auto (by delta)", "Manual"], horizontal=True)
    short = long = None
    width = st.number_input("Width (points)", min_value=5, max_value=200, value=25, step=5)
    delta = 0.16
    if mode.startswith("Auto"):
        delta = st.slider("Short strike delta", 0.05, 0.40, 0.16, 0.01)
    else:
        short = st.number_input("Short strike", min_value=0.0, value=0.0, step=5.0,
                                help="Leave at 0 to auto-pick.") or None
        long = st.number_input("Long strike", min_value=0.0, value=0.0, step=5.0,
                               help="Leave at 0 to use the width.") or None
    credit = st.number_input("Your credit per share (optional)", min_value=0.0, value=0.0, step=0.05,
                             help="Leave at 0 to use mid prices.") or None
    run = st.button("Analyze", type="primary", width="stretch")
    if st.button("Refresh data", width="stretch"):
        st.cache_data.clear()

st.title("SPX Credit Spread Analyzer")

if not run and "result" not in st.session_state:
    st.info("Set up a spread in the sidebar and press **Analyze**.")
    st.stop()

if run:
    with st.spinner("Pulling quotes and running the numbers..."):
        try:
            st.session_state.result = analyze(
                Params(source=source, kind=kind, short=short, long=long, width=width, delta=delta,
                       expiry=expiry, settlement=settlement, credit=credit),
                get_provider(source), get_market(source))
        except Exception as e:
            st.error(str(e))
            st.stop()

r = st.session_state.result
p, s, l, pr = r["params"], r["short"], r["long"], r["probs"]

# headline
st.subheader(f"{'Bull put' if p.kind == 'put' else 'Bear call'} {s['strike']:g}/{l['strike']:g} · "
             f"{r['expiry']} {r['settlement']} · {r['dte']:.1f} DTE")
st.caption(f"{r['source']}{'' if r['realtime'] else ' (delayed)'} · {r['quality']} · "
           f"{r['n_clean']}/{r['n_raw']} quotes usable · SPX {r['spot']:,.2f} · "
           f"options-implied {r['implied_spot']:,.2f}")

c = st.columns(5)
c[0].metric("Profit chance (market)", f"{pr['market']['pop']:.1%}")
c[1].metric("Profit chance (adjusted)", f"{pr['adjusted']['pop']:.1%}",
            f"{(pr['adjusted']['pop'] - pr['market']['pop']) * 100:+.1f} pts")
c[2].metric("Credit", money(r['credit'] * MULTIPLIER), r["credit_source"], delta_color="off")
c[3].metric("Max loss", money(r['max_loss'] * MULTIPLIER))
c[4].metric("Expected value", money(pr['market']['ev'] * MULTIPLIER))

bias_text = {"supports": "supports", "works against": "works against", "neutral": "is neutral for"}[r["verdict"]]
st.write(f"Technicals and news give a combined bias of **{r['combined']:+.2f}**, which "
         f"{bias_text} this spread. Breakeven **{r['breakeven']:,.2f}**, expected move "
         f"**±{r['expected_move']:,.0f}** pts.")
for n in r["notes"]:
    st.warning(n, icon="⚠️")

# chart
F, sd = r["forward"], r["expected_move"]
lo, hi = F - 3.5 * sd, F + 3.5 * sd
grid = np.linspace(lo, hi, 400)
rows = []
for name, label in (("market", "Market (skew)"), ("adjusted", "Adjusted")):
    ST, w = r["dist"][name]
    dens = np.interp(grid, ST, w / np.gradient(ST))
    rows += [{"SPX": x, "Probability density": y, "Distribution": label} for x, y in zip(grid, dens)]
dens_df = pd.DataFrame(rows)
pay_df = pd.DataFrame({"SPX": grid, "P&L ($)": spread_payoff(grid, p.kind, s["strike"], l["strike"],
                                                             r["credit"]) * MULTIPLIER})
marks = pd.DataFrame({"SPX": [r["implied_spot"], s["strike"], l["strike"], r["breakeven"]],
                      "Label": ["SPX", "Short", "Long", "Breakeven"], "ypos": [10, 10, 24, 38]})

x = alt.X("SPX:Q", scale=alt.Scale(domain=[lo, hi]), title="SPX at expiration")
density = alt.Chart(dens_df).mark_area(opacity=0.35).encode(
    x=x, y=alt.Y("Probability density:Q", axis=None, stack=None),
    color=alt.Color("Distribution:N", legend=alt.Legend(orient="top", title=None)))
payoff = alt.Chart(pay_df).mark_line(color="#222", strokeWidth=2).encode(
    x=x, y=alt.Y("P&L ($):Q", title="P&L per contract ($)"))
rules = alt.Chart(marks).mark_rule(strokeDash=[4, 3], color="gray").encode(x="SPX:Q", tooltip=["Label", "SPX"])
text = alt.Chart(marks).mark_text(color="gray", fontSize=11).encode(x="SPX:Q", y=alt.Y("ypos:Q", scale=None), text="Label")
st.altair_chart(alt.layer(density, payoff, rules, text).resolve_scale(y="independent").properties(height=340),
                width="stretch")

# tabs
t1, t2, t3, t4, t5 = st.tabs(["Probabilities", "Greeks", "Technicals", "News & events", "Volatility smile"])

with t1:
    names = {"lognormal": "Single IV (old method)", "market": "Market (skew-aware)", "adjusted": "Adjusted"}
    st.dataframe(pd.DataFrame({
        names[k]: {"Profit at expiry": f"{v['pop']:.1%}", "Max loss at expiry": f"{v['p_max_loss']:.1%}",
                   "Touch short strike": f"{v['p_touch']:.1%}",
                   "Expected value": money(v['ev'] * MULTIPLIER)} for k, v in pr.items()}),
        width="stretch")
    st.caption("Market: the distribution priced into the full option chain. Adjusted: the market view shifted "
               "by the technical/news bias and widened for scheduled events (a conservative stress, since "
               "option prices already include known events).")

with t2:
    st.dataframe(pd.DataFrame({
        "Short leg": [f"{s['iv']:.1%}", f"{s['delta']:.3f}", f"{s['gamma']:.5f}", f"{s['theta']:.2f}", f"{s['vega']:.2f}", f"{s['mid']:.2f}"],
        "Long leg": [f"{l['iv']:.1%}", f"{l['delta']:.3f}", f"{l['gamma']:.5f}", f"{l['theta']:.2f}", f"{l['vega']:.2f}", f"{l['mid']:.2f}"],
        "Spread (per contract)": ["", f"{r['net']['delta']:+.2f}", f"{r['net']['gamma']:+.4f}",
                                  f"{r['net']['theta']:+.2f}", f"{r['net']['vega']:+.2f}", f"{r['credit']:.2f}"],
    }, index=["IV", "Delta", "Gamma", "Theta / day", "Vega / vol pt", "Price"]), width="stretch")

with t3:
    if r["tech"]:
        st.dataframe(pd.DataFrame({tf: {"Score": round(t["score"], 2),
                                        "Trend": "up" if t["trend"] > 0.5 else "down" if t["trend"] < -0.5 else "mixed",
                                        "RSI": round(t["rsi"], 1), "MACD hist": round(t["macd_hist"], 2),
                                        "Close": round(t["close"], 2), "EMA 20": round(t["ema20"], 2),
                                        "EMA 50": round(t["ema50"], 2)} for tf, t in r["tech"].items()}).T,
                     width="stretch")
        st.write(f"Weighted bias: **{r['tech_bias']:+.2f}** (weekly 35%, daily 30%, 4h 20%, 1h 15%)")
    else:
        st.write("No price history available.")

with t4:
    st.write("**Scheduled events before expiration**")
    if r["events"]:
        st.dataframe(pd.DataFrame([{"When (ET)": e["when"].strftime("%a %b %d %H:%M"), "Event": e["event"],
                                    "Vol bump": f"{e['vol_bump']:.0%}"} for e in r["events"]]),
                     hide_index=True, width="stretch")
    else:
        st.write("None found in events.csv.")
    st.write(f"**Headlines** ({r['news']['engine']} sentiment, average {r['news']['sentiment']:+.2f})")
    if r["news"]["scored"]:
        st.dataframe(pd.DataFrame(r["news"]["scored"], columns=["Headline", "Sentiment"]).round(2),
                     hide_index=True, width="stretch")

with t5:
    sm = r["smile"]
    if sm.fitted:
        kk = np.linspace(sm.k.min(), sm.k.max(), 200)
        fit = pd.DataFrame({"Strike": F * np.exp(kk), "IV": sm(kk)})
        obs = pd.DataFrame({"Strike": F * np.exp(sm.k), "IV": sm.iv})
        st.altair_chart(
            alt.Chart(obs).mark_circle(size=25, opacity=0.6).encode(x="Strike:Q", y=alt.Y("IV:Q", axis=alt.Axis(format="%")))
            + alt.Chart(fit).mark_line(color="#d62728").encode(x="Strike:Q", y="IV:Q"),
            width="stretch")
        st.caption("Dots: implied vol from out-of-the-money quotes. Line: fitted smile used for the probabilities.")
    else:
        st.write("Not enough clean quotes to fit a smile.")

st.divider()
st.caption("Estimates only. Not financial advice.")
