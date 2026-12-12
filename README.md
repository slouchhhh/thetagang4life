# SPX Credit Spread Analyzer

A tool I built to answer one question before putting on an SPX credit spread: **what are the real odds this thing expires profitable?**

Most probability-of-profit numbers you see (including the ones on broker screens) come from a single implied volatility plugged into a bell curve. That ignores the fact that SPX downside puts are always priced richer than upside calls. This tool uses the whole option chain instead, and then layers in technicals across four timeframes, news sentiment, and the economic calendar.

It works from the command line or a simple browser GUI, and it can pull real-time quotes from Schwab or Tradier if you have an account.

![GUI screenshot](docs/screenshot.png)

## What goes into it

- **The full option chain.** It cleans up the quotes, gets the SPX forward from put-call parity, fits the volatility smile, and pulls out the probability distribution the market is actually pricing.
- **Greeks.** Delta, gamma, theta and vega for each leg and for the spread as a whole. Each leg uses its own implied vol.
- **Technicals.** EMA 20/50 trend, RSI and MACD on the 1-hour, 4-hour, daily and weekly charts. Longer timeframes count more (15/20/30/35%).
- **News.** Sentiment on recent S&P 500 headlines, scored with VADER.
- **Economic calendar.** Any FOMC decisions, CPI reports or jobs reports that land before expiration (from `events.csv`).

## The three probabilities

Every result shows three versions side by side:

| | What it is |
|---|---|
| **Single IV** | The textbook way: one vol, one bell curve. I keep it in so you can see how far off it can be. |
| **Market (skew-aware)** | What the full option chain implies. This is the one I trust most. |
| **Adjusted** | The market view, nudged up to 0.2 standard deviations toward whatever the technicals and news are saying, and widened a bit if a big scheduled event lands before expiration. |

The adjusted number is a heuristic, not a forecast. Option prices already bake in known events like FOMC, so the widening is really a conservative stress test.

## How the math works

1. **Clean the quotes.** Toss strikes with no bid, crossed markets, spreads wider than half the mid, or quotes more than two hours older than the rest. On nights and weekends when every bid is zero, it falls back to last trades and tells you.
2. **Find the forward.** Put-call parity: `F = K + e^(rT)(C − P)`, taking the median over the strikes closest to the money. This picks up dividends and rates exactly as the market prices them, and it still works when the index quote itself is delayed.
3. **Fit the smile.** Solve for implied vol on each out-of-the-money option, then fit a weighted polynomial across strikes. Past the last quoted strike it keeps going in a straight line, because a flat clamp creates a fake spike in the distribution.
4. **Get the distribution.** Breeden-Litzenberger: `P(S_T < K) = e^(rT) · ∂Put/∂K`. Probability of profit, odds of max loss and expected value all come from running the spread's payoff over that distribution.
5. **Get the clock right.** SPXW weeklies settle at the 4:00pm close. Monthly SPX options are AM-settled, so their clock stops at the 9:30am open. A few days out, that difference adds up.
6. **Use the real rate.** The risk-free rate comes from the 13-week T-bill (`^IRX`) instead of a hardcoded number.

A good gut check that the math works: under the market distribution, a fairly priced spread should be worth about $0 on average, and it comes out right there.

## Getting started

```bash
git clone https://github.com/<your-username>/spx-credit-spread-analyzer.git
cd spx-credit-spread-analyzer
python -m venv .venv && source .venv/bin/activate   # on Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### GUI

```bash
streamlit run app.py
```

It opens in your browser. Pick a data source, spread type, expiration and strikes (or let it pick the short strike by delta), and hit **Analyze**. Tabs at the bottom show the probabilities, Greeks, technicals, news and events, and the fitted vol smile.

### Command line

```bash
python analyzer.py                                       # ~16-delta put spread, 25 wide, Yahoo data
python analyzer.py --demo                                # fake data, no internet needed
python analyzer.py --type call --delta 0.20 --width 10
python analyzer.py --short 5800 --long 5775 --expiry 2026-12-19 --credit 3.10
python analyzer.py --source schwab                       # real-time, see BROKERS.md
python analyzer.py --expiry 2027-01-15 --settlement AM   # monthly AM-settled SPX
```

| Flag | What it does |
|---|---|
| `--source` | `yahoo` (default), `schwab`, `tradier` or `demo` |
| `--type` | `put` for a bull put spread, `call` for a bear call spread |
| `--short` / `--long` | Pick the strikes yourself. Leave out `--short` and it auto-picks by delta |
| `--width` / `--delta` | Width and target short delta for auto-picking (25 and 0.16 by default) |
| `--expiry` | `YYYY-MM-DD`. Defaults to the nearest expiration at least 5 days out |
| `--settlement` | `PM` for SPXW (default) or `AM` for monthly SPX |
| `--credit` | Your actual fill per share, if you want to plug it in instead of using mids |

## Real-time data

Yahoo works out of the box but its option quotes are delayed. If you have a Schwab or Tradier account, **[BROKERS.md](BROKERS.md)** walks through hooking it up. The short version: copy `.env.example` to `.env`, add your keys, and run with `--source schwab` or `--source tradier`.

## Keeping the calendar up to date

`events.csv` has FOMC decisions, CPI reports and jobs reports through the end of 2027, taken from the Fed and BLS release schedules. When they publish new dates, just add rows. The `vol_bump` column controls how much each event widens the adjusted distribution.

## Project layout

```
analyzer.py          command-line version
app.py               Streamlit GUI
events.csv           economic calendar
spxspread/
  pricing.py         Black-76 pricing, implied vol solver, Greeks
  density.py         quote cleanup, parity forward, smile fit, market-implied distribution
  signals.py         technicals, headline sentiment, calendar
  providers.py       Yahoo, Schwab, Tradier and demo data
  engine.py          ties everything together
tests/               pytest suite (runs offline)
```

Run the tests with `pytest -q`.

## Known limitations

- Probabilities are at expiration. They don't account for closing early, commissions or slippage.
- The technical/news adjustment is a rule of thumb that hasn't been backtested yet.
- VADER was built for social media, not financial headlines, so treat the sentiment score loosely.
- Outside market hours, every data source shows stale quotes.

## What I want to add next

- Backtest the adjusted probabilities against how past spreads actually settled
- Swap VADER for FinBERT, a finance-specific sentiment model
- Iron condor support (a put spread plus a call spread)

## Credits

The Streamlit user interface (`app.py`) was built with help from [Claude](https://claude.ai) by Anthropic.

## Disclaimer

This is a personal project for learning, not financial advice. Options trading carries real risk of loss.
