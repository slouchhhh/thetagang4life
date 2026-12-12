# Connecting broker data

Yahoo Finance works without any setup, but its option quotes are delayed and its implied volatilities are unreliable when the market is closed. If you have a Schwab or Tradier account, you can pull **real-time** SPX option quotes instead, at no extra cost.

Only the option chain (and the SPX quote) comes from your broker. Candles for the technicals, VIX, the T-bill rate and news still come from Yahoo, because 1-hour-and-up signals don't need tick-level data.

> **Keep your keys secret.** Your keys go in a file called `.env`, which is already listed in `.gitignore`, so git won't upload it. Never paste keys into the code, and never commit `.env` or `schwab_token.json`. If you ever do, revoke the keys right away from your broker's developer dashboard.

Start by copying the template:

```bash
cp .env.example .env
```

---

## Schwab

You need a Schwab brokerage account. API access is free.

### 1. Register an app (one-time, takes a few days)

1. Go to **developer.schwab.com** and create a developer account. Use the **same email** as your brokerage account.
2. From the dashboard, choose **Create App**.
3. **API product:** pick **Accounts and Trading Production** (some versions of the site call it *Trader API – Individual*).
4. **Callback URL:** enter exactly `https://127.0.0.1:8182`. No trailing slash. It has to match your `.env` character for character.
5. Submit. The app first shows **Approved – Pending**. It doesn't work yet. Wait until it says **Ready For Use**, which can take a few days.
6. Open the app and copy the **App Key** and **Secret**.

### 2. Add your keys to `.env`

```
SCHWAB_API_KEY=your-app-key
SCHWAB_APP_SECRET=your-secret
SCHWAB_CALLBACK_URL=https://127.0.0.1:8182
SCHWAB_TOKEN_PATH=schwab_token.json
```

### 3. Log in the first time

```bash
python analyzer.py --source schwab
```

A browser window opens to Schwab's login page. Sign in and approve access. Your browser may warn that the `127.0.0.1` page isn't secure. That's expected, because the redirect goes to your own computer, so continue. The library then saves a token to `schwab_token.json`, and future runs don't need the browser.

**Every 7 days** Schwab expires the token. When that happens, delete `schwab_token.json` and log in again.

### Troubleshooting

| Problem | Fix |
|---|---|
| "Invalid callback URL" / redirect error | The callback in `.env` must match the one on your app exactly, including `https` and the port |
| 401 Unauthorized | App isn't "Ready For Use" yet, or the token expired: delete `schwab_token.json` and log in again |
| Missing SCHWAB_API_KEY | `.env` isn't in the project folder, or the variable name is misspelled |

---

## Tradier

You need a Tradier brokerage account. Real-time data comes with it at no extra charge.

### 1. Get a token

1. Log in at **tradier.com** and open **Settings → API Access**.
2. Copy your **production access token**.

The same page also shows a **sandbox** token. Sandbox data is delayed and has **no index quotes**. The analyzer still works with it, because it works out the SPX level from the option prices, but use the production token if you want real-time data.

### 2. Add it to `.env`

```
TRADIER_TOKEN=your-token
TRADIER_SANDBOX=false
```

### 3. Run it

```bash
python analyzer.py --source tradier
```

There's no browser login, and the token doesn't expire unless you regenerate it.

### Troubleshooting

| Problem | Fix |
|---|---|
| 401 Unauthorized | Wrong token, or a sandbox token with `TRADIER_SANDBOX=false` (or the other way around) |
| Quotes look 15 minutes old | You're on the sandbox. Switch to the production token |

---

## In the GUI

Run `streamlit run app.py` and pick **Schwab** or **Tradier** from the **Data source** menu. For Schwab, do the first-time login from the command line first (step 3 above) so the token file exists.

## Checking it worked

The report header shows the data source and quote quality:

```
 Data: Schwab, live quotes, 412/520 quotes usable
```

If you see `last trades` instead of `live quotes`, the market is probably closed. Run it during market hours, 9:30am–4:15pm ET.

## Adding another broker

Write a class in `spxspread/providers.py` with three methods, `spot()`, `expirations()` and `chain(expiry)`, that returns the common chain format described at the top of that file. Then register it in `PROVIDERS`. The Tradier class is about 40 lines and makes a good template.
