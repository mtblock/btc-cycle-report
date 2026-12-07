"""
Standalone weekly BTC cycle report: no credentials, no personal data, no
trading positions - just public price history in, an HTML email out. Meant
to run on GitHub Actions, which (unlike a Claude cloud routine's sandboxed
egress) has normal outbound internet access, so it can hit a live price
API directly for same-day data rather than a delayed static mirror.

Three independent situational-awareness datapoints, deliberately not
blended into a single verdict: how stretched price is (z-score/Mayer/30d
return, each with a historical percentile), where today sits in the
halving cycle (a 370-550 day window on each side of a halving - before the
next one for buying, after the last one for selling, since that's where
the three past cycle tops actually landed: 367, 526 and 548 days post
halving), and Pi Cycle Top (a sell-only signal; it has no buy-side
meaning).
"""
import datetime as dt
import os
import smtplib
import subprocess
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

# blockchain.com's charts API - free, no key, no signup. CoinGecko's
# equivalent endpoint now 401s without a (free but signup-required) API
# key, which is why this isn't using that instead. Its daily series buckets
# one point per UTC calendar day, and that day's point isn't published
# until some time after the day is actually over - so the live ticker
# below overlays today's real price on top of it, rather than trusting
# whatever this series' last row happens to say "today".
PRICE_HISTORY_URL = "https://api.blockchain.info/charts/market-price"
LIVE_TICKER_URL = "https://blockchain.info/ticker"

# The schedule fires Monday 00:00 UTC (= Sunday evening here) on purpose,
# but the date shown in the email should match the recipient's calendar
# day, not UTC's - otherwise a report sent Sunday evening reads as if it
# were written a day in the future.
REPORT_TIMEZONE = ZoneInfo("America/Chicago")

REPO_URL = "https://github.com/mtblock/btc-cycle-report"

# Actual halving dates through the 4th; 5th-7th are projections, each the
# last confirmed date + 1461 days (210,000 blocks x the 10-minute block
# target = ~1458.3 days; 1461 is the standard round-number approximation).
HALVING_DATES = [
    dt.date(2012, 11, 28),
    dt.date(2016, 7, 9),
    dt.date(2020, 5, 11),
    dt.date(2024, 4, 20),
    dt.date(2028, 4, 20),
    dt.date(2032, 4, 20),
    dt.date(2036, 4, 20),
]

# 370-550 days after a halving is where the three past cycle tops landed
# (2013-11-30: 367d; 2017-12-17: 526d; 2021-11-10: 548d) - historically
# grounded, not guessed. The buy side mirrors that same band on the other
# side of the NEXT halving (anticipatory accumulation).
WINDOW_LOW_DAYS = 370
WINDOW_HIGH_DAYS = 550
MARGIN_DAYS = 20  # flag a close/marginal call when this near an active window's edge


def fetch_prices() -> tuple[pd.Series, str]:
    """Daily close prices indexed by date, plus a note on the source."""
    resp = requests.get(PRICE_HISTORY_URL, params={"timespan": "all", "format": "json", "sampled": "false"}, timeout=30)
    resp.raise_for_status()
    values = resp.json()["values"]
    dates = [dt.datetime.fromtimestamp(v["x"], tz=dt.timezone.utc).date() for v in values]
    prices = [v["y"] for v in values]
    closes = pd.Series(prices, index=pd.DatetimeIndex(dates), name="close")
    closes = closes[closes > 0]  # drop the pre-trading placeholder zeros at the start of the series
    closes = closes[~closes.index.duplicated(keep="last")].sort_index()
    return closes, f"{closes.index[0].date()} to {closes.index[-1].date()}"


def fetch_live_price() -> float:
    resp = requests.get(LIVE_TICKER_URL, timeout=15)
    resp.raise_for_status()
    return float(resp.json()["USD"]["last"])


def overlay_live_price(closes: pd.Series, today: dt.date) -> pd.Series:
    """
    Replaces whatever closes' last row says "today" with the actual live
    ticker price - the daily chart series' most recent row is stale by
    construction, not by bug, since a day's point can't be finalized until
    the day is over. `today` is the caller's single definition of "today"
    (report_date) - this doesn't get to invent its own.
    """
    live_price = fetch_live_price()
    closes = closes[closes.index.date != today]
    closes.loc[pd.Timestamp(today)] = live_price
    return closes.sort_index()


def last_commit_date() -> dt.date | None:
    """None if this isn't running inside a git checkout (e.g. a stripped-down local test)."""
    try:
        result = subprocess.run(["git", "log", "-1", "--format=%cI"], capture_output=True, text=True, check=True)
        return dt.datetime.fromisoformat(result.stdout.strip()).date()
    except (subprocess.CalledProcessError, FileNotFoundError, ValueError):
        return None


def percentile_rank(value: float, series: pd.Series) -> float:
    return float((series.dropna() < value).mean() * 100)


def ordinal(n: float) -> str:
    n = int(round(n))
    if n == 0:
        return "<1st"
    if 11 <= n % 100 <= 13:
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def describe_percentile(pct: float) -> str:
    if pct <= 50:
        return f"bottom {ordinal(pct)} percentile (stretched to the downside)"
    return f"top {ordinal(100 - pct)} percentile (stretched to the upside)"


def classify_stretch(avg_percentile: float) -> str:
    if avg_percentile <= 10:
        return "extremely oversold"
    if avg_percentile <= 30:
        return "oversold"
    if avg_percentile >= 90:
        return "extremely overbought"
    if avg_percentile >= 70:
        return "overbought"
    return "near its historical norm"


def compute_stretch(closes: pd.Series) -> dict:
    log_returns = np.log(closes / closes.shift(1))

    ma_20 = closes.rolling(20).mean()
    vol_20d = log_returns.rolling(20).std()
    z_series = (closes / ma_20 - 1) / (vol_20d * np.sqrt(20))

    ma_200 = closes.rolling(200).mean()
    mayer_series = closes / ma_200

    return_30d_series = closes / closes.shift(30) - 1

    last_year = closes.tail(365)
    ath = closes.max()
    price = closes.iloc[-1]
    price_date = closes.index[-1].date()

    z20, mayer, ret30 = z_series.iloc[-1], mayer_series.iloc[-1], return_30d_series.iloc[-1]
    z20_pct = percentile_rank(z20, z_series)
    mayer_pct = percentile_rank(mayer, mayer_series)
    ret30_pct = percentile_rank(ret30, return_30d_series)
    avg_pct = (z20_pct + mayer_pct + ret30_pct) / 3

    return {
        "price": price, "price_date": price_date,
        "z20": z20, "z20_pct": z20_pct,
        "mayer": mayer, "mayer_pct": mayer_pct,
        "ret30": ret30, "ret30_pct": ret30_pct,
        "off_high": price / last_year.max() - 1,
        "off_low": price / last_year.min() - 1,
        "dd_ath": price / ath - 1,
        "avg_pct": avg_pct,
        "classification": classify_stretch(avg_pct),
    }


def compute_pi_cycle(closes: pd.Series) -> dict:
    ma_111 = closes.rolling(111).mean()
    ma_350 = closes.rolling(350).mean()
    ratio_series = ma_111 / (2 * ma_350)
    ratio = ratio_series.iloc[-1]
    return {"ratio": ratio, "pct": percentile_rank(ratio, ratio_series), "triggered": bool(ratio >= 1.0)}


def compute_halving(today: dt.date) -> dict:
    past = [h for h in HALVING_DATES if h <= today]
    future = [h for h in HALVING_DATES if h > today]
    last_halving, next_halving = max(past), min(future)
    days_since = (today - last_halving).days
    days_until = (next_halving - today).days
    cycle_length = (next_halving - last_halving).days
    cycle_phase = days_since / cycle_length * 100

    in_buy_window = WINDOW_LOW_DAYS <= days_until <= WINDOW_HIGH_DAYS
    in_sell_window = WINDOW_LOW_DAYS <= days_since <= WINDOW_HIGH_DAYS

    if in_buy_window:
        status = f"IN BUY WINDOW ({WINDOW_LOW_DAYS}-{WINDOW_HIGH_DAYS}d before next halving)"
        dist = min(abs(days_until - WINDOW_LOW_DAYS), abs(days_until - WINDOW_HIGH_DAYS))
        color = "#1a7a3c"
    elif in_sell_window:
        status = f"IN SELL WINDOW ({WINDOW_LOW_DAYS}-{WINDOW_HIGH_DAYS}d after last halving)"
        dist = min(abs(days_since - WINDOW_LOW_DAYS), abs(days_since - WINDOW_HIGH_DAYS))
        color = "#c0392b"
    else:
        status = "NEUTRAL - outside both windows"
        dist = None
        color = "#5a5a5a"

    if dist is not None and dist <= MARGIN_DAYS:
        status += f" (marginal - within {dist}d of the window's edge)"

    return {
        "last_halving": last_halving, "next_halving": next_halving,
        "days_since": days_since, "days_until": days_until,
        "cycle_phase": cycle_phase, "status": status, "color": color,
        "in_buy_window": in_buy_window, "in_sell_window": in_sell_window,
    }


def build_headline(stretch: dict, halving: dict, pi: dict) -> tuple[str, str]:
    headline = (
        f"{stretch['classification'].capitalize()} (avg percentile {stretch['avg_pct']:.0f} across the three stretch measures), "
        f"{halving['cycle_phase']:.0f}% through the current halving cycle and {halving['status'].lower()}."
    )
    if pi["triggered"]:
        headline += " Pi Cycle Top has fired - historically a strong top signal."
    elif pi["pct"] >= 85:
        headline += " Pi Cycle Top is closing in on a signal."

    if stretch["classification"] in ("extremely oversold", "oversold"):
        color = "#1a7a3c"
    elif stretch["classification"] in ("extremely overbought", "overbought"):
        color = "#c0392b"
    else:
        color = "#5a5a5a"
    return headline, color


def build_html(
    stretch: dict, halving: dict, pi: dict, headline: str, headline_color: str,
    source_note: str, report_date: dt.date, days_since_commit: int | None,
) -> str:
    pi_color = "#c0392b" if pi["triggered"] else "#5a5a5a"
    pi_status = "TRIGGERED - ratio has crossed 1.0 (historical top signal)" if pi["triggered"] \
        else f"not triggered - ratio is at {pi['ratio']:.0%} of the 1.0 sell level"

    cell = 'style="padding:3px 0;color:#666;background-color:#ffffff;"'
    val = 'style="padding:3px 0;text-align:right;color:#222;background-color:#ffffff;"'
    val_bold = 'style="padding:3px 0;text-align:right;font-weight:600;background-color:#ffffff;color:{}"'

    if days_since_commit is None:
        commit_note = ""
    else:
        commit_note = f" {days_since_commit} days since the last commit to the repo (GitHub disables the schedule after 60 idle days)."

    return f"""<html><head><meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light"></head>
<body style="margin:0;padding:0;background-color:#ffffff;" bgcolor="#ffffff">
<div style="font-family:-apple-system,Helvetica,Arial,sans-serif;max-width:600px;margin:0 auto;background-color:#ffffff;color:#222;" bgcolor="#ffffff">
  <div style="background-color:{headline_color};color:#ffffff;padding:16px 20px;border-radius:8px 8px 0 0;" bgcolor="{headline_color}">
    <div style="font-size:13px;color:#ffffff;opacity:0.85;margin-bottom:4px;">BTC Cycle Report &mdash; {report_date}</div>
    <div style="font-size:17px;font-weight:600;line-height:1.4;color:#ffffff;">{headline}</div>
  </div>
  <div style="background-color:#ffffff;border:1px solid #e5e5e5;border-top:none;border-radius:0 0 8px 8px;padding:4px 20px 16px;" bgcolor="#ffffff">
    <h3 style="margin-top:18px;margin-bottom:6px;font-size:13px;color:#777;text-transform:uppercase;letter-spacing:0.05em;">How Stretched Is Price?</h3>
    <table style="width:100%;border-collapse:collapse;font-size:14px;background-color:#ffffff;" bgcolor="#ffffff">
      <tr><td {cell}>Price</td><td {val}>${stretch['price']:,.2f} (as of {stretch['price_date']})</td></tr>
      <tr><td {cell}>20d stretch z-score</td><td {val}>{stretch['z20']:+.2f} &mdash; {describe_percentile(stretch['z20_pct'])}</td></tr>
      <tr><td {cell}>Mayer Multiple</td><td {val}>{stretch['mayer']:.2f} &mdash; {describe_percentile(stretch['mayer_pct'])}</td></tr>
      <tr><td {cell}>30-day return</td><td {val}>{stretch['ret30']:+.1%} &mdash; {describe_percentile(stretch['ret30_pct'])}</td></tr>
      <tr><td {cell}>Off 52wk high / low</td><td {val}>{stretch['off_high']:+.1%} / {stretch['off_low']:+.1%}</td></tr>
      <tr><td {cell}>Drawdown from ATH</td><td {val}>{stretch['dd_ath']:+.1%}</td></tr>
    </table>
    <h3 style="margin-top:18px;margin-bottom:6px;font-size:13px;color:#777;text-transform:uppercase;letter-spacing:0.05em;">Halving Cycle</h3>
    <table style="width:100%;border-collapse:collapse;font-size:14px;background-color:#ffffff;" bgcolor="#ffffff">
      <tr><td {cell}>Last halving</td><td {val}>{halving['last_halving']} ({halving['days_since']} days ago)</td></tr>
      <tr><td {cell}>Next halving (projected)</td><td {val}>{halving['next_halving']} ({halving['days_until']} days away)</td></tr>
      <tr><td {cell}>Cycle phase</td><td {val}>{halving['cycle_phase']:.0f}% through ~4yr cycle</td></tr>
      <tr><td {cell}>Rule status</td><td {val_bold.format(halving['color'])}>{halving['status']}</td></tr>
    </table>
    <h3 style="margin-top:18px;margin-bottom:6px;font-size:13px;color:#777;text-transform:uppercase;letter-spacing:0.05em;">Pi Cycle Top</h3>
    <table style="width:100%;border-collapse:collapse;font-size:14px;margin-bottom:6px;background-color:#ffffff;" bgcolor="#ffffff">
      <tr><td {cell}>111d / 2&times;350d MA ratio</td><td {val}>{pi['ratio']:.2f} &mdash; {describe_percentile(pi['pct'])}</td></tr>
      <tr><td {cell}>Status</td><td {val_bold.format(pi_color)}>{pi_status}</td></tr>
    </table>
    <div style="font-size:11px;color:#999;background-color:#ffffff;padding-top:10px;border-top:1px solid #eee;margin-top:10px;">
      Data source: {source_note}. Situational awareness only - not a trade signal, not tied to any position.
    </div>
    <div style="font-size:11px;color:#999;background-color:#ffffff;padding-top:6px;">
      <a href="{REPO_URL}" style="color:#5a5a5a;">{REPO_URL}</a>{commit_note}
    </div>
  </div>
</div>
</body></html>"""


def send_email(subject: str, html: str, plain: str):
    sender = os.environ["GMAIL_ADDRESS"]
    password = os.environ["GMAIL_APP_PASSWORD"]
    recipient = os.environ["RECIPIENT_EMAIL"]

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    msg.attach(MIMEText(plain, "plain"))
    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(sender, password)
        server.sendmail(sender, recipient, msg.as_string())


def main():
    report_date = dt.datetime.now(REPORT_TIMEZONE).date()

    closes, history_range = fetch_prices()
    closes = overlay_live_price(closes, report_date)
    source_note = f"blockchain.info daily history ({history_range}) with today's price ({report_date}) from its live ticker"

    stretch = compute_stretch(closes)
    halving = compute_halving(report_date)
    pi = compute_pi_cycle(closes)

    days_since_commit = None
    commit_date = last_commit_date()
    if commit_date is not None:
        days_since_commit = (report_date - commit_date).days

    headline, headline_color = build_headline(stretch, halving, pi)
    html = build_html(stretch, halving, pi, headline, headline_color, source_note, report_date, days_since_commit)
    subject = f"BTC Cycle Report - {report_date} - {stretch['classification']}"

    print(headline)
    send_email(subject, html, plain=headline)


if __name__ == "__main__":
    main()
