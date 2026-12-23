# Trading bot

Long-only daily swing bot for highly liquid US stocks and ETFs. Technicals pick the
setup, SEC filings and market conditions set conviction and size, and ATR/structure
stops with multi-R targets keep losses small relative to wins. It trades through Alpaca,
**on paper by default**.

> Read "What the backtest says" before using real money. The entry signal has not
> shown an edge over random entries.

## Use

```bash
pip install -r requirements.txt
python -m bot backtest            # history, no keys needed
python -m bot robust              # parameter sensitivity and random-entry control
python -m bot research            # entry signals versus a matched control (--fresh: second list)
python -m bot scan                # latest signals, sends nothing
python -m bot run                 # after-close cycle on your Alpaca PAPER account
```


## Paper trading on GitHub Actions

`.github/workflows/paper-trading.yml` runs every weekday at 22:17 UTC, after the New York close.

1. In Alpaca, switch to the **Paper** account and generate API keys.
2. In this repository: Settings > Secrets and variables > Actions > New repository secret.
   Add `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`. Until both exist, the workflow does nothing.
3. Actions > Paper trading > Run workflow, mode `check`. It places a 1-share SPY order at half
   the market price, confirms the stop is attached, cancels it and prints `CHECK PASSED`.

Positions, `journal.csv` and the latest logs are saved on the `paper-state` branch. Do not edit
`state.json` there. To stop new entries, add a file named `HALT` to that branch; to stop everything,
disable the workflow (stops already at Alpaca stay active). GitHub emails you if a run fails.

To run it on your own machine instead, set the same two variables and use `python -m bot check`
and then `python -m bot run` once per weekday after 16:15 New York time. Use one or the other,
never both: each keeps its own record of positions.

## Dashboard on Vercel

A read-only page (`public/`, `api/`) with account value, return versus SPY, positions with their
stops, waiting orders and closed trades. It reads the Alpaca paper account and cannot trade.

1. In Vercel: Add New > Project, import this repository and deploy. No build settings are needed.
2. Settings > Environment Variables: add `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY` (paper keys) and
   `DASHBOARD_PASSWORD` (12+ characters), then redeploy.

These are separate from the GitHub secrets: GitHub trades, Vercel only displays.

Real money needs live keys, `run --live`, and `TRADING_BOT_LIVE=I_ACCEPT_THE_RISK`.
A `HALT` file in the state folder stops new entries; open positions are still managed. Set `SEC_USER_AGENT` to your own contact string for SEC requests.

## How it adapts

| Layer | Behaviour |
|---|---|
| Regime, per symbol | `trend`: breakouts and pullbacks. `range`: pullbacks, half size. `recovery`: breakouts, half size. `down`: no trades. |
| Fundamentals, stocks | Revenue growth and acceleration, operating margin and trend, profitability, operating cash flow, dilution. Dated by SEC filing date. Below 0.35 is a veto. |
| Fundamentals, ETFs | Average score of the largest holdings (SOXL: NVDA, AVGO, AMD, MU). IWM uses macro only. |
| Macro | SPY trend, credit versus Treasuries (HYG/IEF), realized volatility. |
| Volatility | Stop is under the setup's structure, clamped to 0.8-1.25 ATR, so it widens and narrows with the asset. |
| Earnings | No entry within 6 days of the estimated date; exits beforehand unless already at +2R. |

**Trade:** limit order for the next session only, never chased more than 0.25 ATR above the
signal close. Target 5R (pullback) or 8R (breakout), and at least 3:1 from the worst
allowed fill. Stop to breakeven at +1.5R, 3 ATR trail from +2R, time stop after 15 bars.

**Risk:** at most 0.75% of equity per trade, 3% total open risk, 35% per position, 60% and two
positions per cluster, no margin. SOXL counts at 3x. Size halves after an 8% drawdown
and quarters after 15%.

All settings are in `config.toml`.

## What the backtest says

June 2015 to 23 Dec 2026, 3 bps slippage per side, dividends and cash interest ignored:

| | Bot | SPY buy and hold (price only) |
|---|---|---|
| CAGR | 5.7% | 11.4% |
| Max drawdown | -14.0% | -34.1% |
| Sharpe | 0.69 | 0.69 |
| Average exposure | 37% | 100% |

765 trades, 31.6% winners, average win 2.87R, average loss 0.91R (3.2:1), +0.29R per trade.

- **Entries do not beat random.** Eight controls that entered on random uptrend/range days with
  the same exits made 2.9%-7.8% CAGR and +0.17R to +0.35R, which brackets the bot. The
  result comes from the regime filter, exits, sizing and symbol list.
- **The symbol list has hindsight.** NVDA, MU, TSLA and others are included because they are
  known winners. Without NVDA, MU, TSLA, AMZN and PLTR, CAGR is 1.8%; with only the four ETFs, 1.3%.
  Equal-weight holding of the list made far more, with a -49% drawdown.
- **Tighter is not better.** Stops up to 2.5 ATR gave a higher Sharpe (0.88-0.91) than 1.25 ATR.
- **Fundamentals added little:** Sharpe 0.71 with them neutralized.
- **Stops do not cap gaps.** About 5% of trades lost more than 1.2R; the worst lost 2.3R.
- 2022 had 30 trades and 3% winners. The ten best trades made over half of all R.
- NBIS has only 5 trades, too few to judge. Its earnings dates are not detected; add them to
  `config.toml` or the bot will hold through reports.

The settings were chosen before testing and were not tuned to improve these figures.

## Search for a better entry

`bot/research.py` tested 13 entries (the current two plus dips, 52-week highs, squeezes, volume
thrusts, earnings drift, 12-month momentum and relative technical score) on 77 symbols
chosen by 2015 size. Each was compared with entering on every other eligible day, using the bot's
stops and exits. The pass mark was an edge with t >= 1.65 on data not used to choose the signal.

| Finalist | Where it was found | Unseen data | Result |
|---|---|---|---|
| Top 20% technical score that day | 2015-2020: +0.08R, t 1.7 | 2021-2026: -0.05R, t -1.4 | failed |
| Buying strong earnings reactions | both periods: +0.23R / +0.29R | 127 other stocks: +0.02R, t 0.3 | failed |

Nothing passed, so **the entry rules are unchanged**. These periods and lists are now used up:
picking a winner from the printed tables would be curve fitting. A new idea needs new
data, such as intraday bars, analyst estimate revisions, or forward paper trading. Both lists
omit companies that were later acquired or delisted.

## Limits

The Alpaca client is tested against a fake broker only, so run `check` first and compare
each cycle with the Alpaca dashboard. Daily bars cannot show intraday order; when a
bar touches stop and target, the backtest assumes the stop. Yahoo's endpoint is
unofficial; set `source = "alpaca"` once you have keys. Not financial advice.
