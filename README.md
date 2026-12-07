# BTC Cycle Report

A weekly email with three independent, situational-awareness datapoints about
Bitcoin's price: how stretched it is (20d z-score, Mayer Multiple, 30-day
return, each with a historical percentile rank), where today sits relative to
the halving cycle (a 370-550 day window on each side of a halving, matching
where the last three cycle tops actually landed), and Pi Cycle Top (a
sell-only signal). These are presented independently, not blended into a
single buy/sell verdict - it's a report, not a trading bot.

No credentials to a trading account, no positions, no personal data beyond
the recipient address (which is a secret, not committed to the repo). Runs on
a public repo on purpose: the data and logic are public BTC price history and
open-source math, nothing sensitive.

## Why this exists

A version of this ran as a Claude cloud routine, but that sandbox's network
policy blocks direct calls to crypto price APIs (CoinGecko, CoinCap, etc.),
forcing a fallback to a statically-mirrored CSV that lagged 1-2 days behind
real time. GitHub Actions runners have normal outbound internet access, so
this version hits CoinGecko directly (with that same CSV as a fallback if
CoinGecko is ever unreachable or rate-limited).

## Setup

1. **Fork or clone this repo** under your own GitHub account (it needs to be
   a repo you control, so you can add secrets to it).
2. Go to **Settings → Secrets and variables → Actions → New repository
   secret** and add three secrets:
   - `GMAIL_ADDRESS` - the Gmail address to send FROM.
   - `GMAIL_APP_PASSWORD` - an app-specific password for that account (not
     your real Gmail password). Generate one at
     [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)
     (requires 2-Step Verification to be enabled on the account first).
   - `RECIPIENT_EMAIL` - the address to send the report TO.
3. The workflow (`.github/workflows/weekly_report.yml`) runs every Monday at
   00:00 UTC. To test it immediately, go to the **Actions** tab → "Weekly BTC
   Cycle Report" → **Run workflow**.

## A note on the schedule

GitHub disables `schedule` triggers on a repo after 60 days with no commits.
If the weekly email stops arriving and there's no error in the Actions tab,
check whether the schedule got disabled for that reason - a trivial commit
(or just re-enabling it in the Actions tab) re-arms it.

## Local testing

```
pip install -r requirements.txt
GMAIL_ADDRESS=you@gmail.com GMAIL_APP_PASSWORD=xxxx RECIPIENT_EMAIL=you@gmail.com python report.py
```
