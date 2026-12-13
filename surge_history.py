import os
import json
import time
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from statistics import median

ET = ZoneInfo("America/New_York")
DAYS = 90
BATCH = 100
FEED = os.getenv("ALPACA_FEED", "iex")

KEY = os.environ["ALPACA_API_KEY"].strip()
SECRET = os.environ["ALPACA_SECRET_KEY"].strip()

if not KEY or not SECRET:
    raise RuntimeError("Alpaca API credentials missing")

HEADERS = {
    "APCA-API-KEY-ID": KEY,
    "APCA-API-SECRET-KEY": SECRET
}

DATA = "https://data.alpaca.markets/v2"
TRADE = "https://paper-api.alpaca.markets/v2"


def api(base, path, **params):
    url = base + "/" + path

    if params:
        url += "?" + urllib.parse.urlencode(params)

    req = urllib.request.Request(
        url, headers=HEADERS
    )

    for attempt in range(5):
        try:
            with urllib.request.urlopen(
                req, timeout=60
            ) as response:
                return json.load(response)

        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise RuntimeError(
                    "Alpaca authentication failed: "
                    "check API keys and paper/live endpoint"
                ) from e

            if e.code == 403:
                raise RuntimeError(
                    "Alpaca access forbidden: "
                    "check account and data permissions"
                ) from e

            if e.code not in (429, 500, 502, 503, 504):
                raise

            if attempt == 4:
                raise

            time.sleep(2 ** (attempt + 1))


def universe():
    assets = api(
        TRADE,
        "assets",
        status="active",
        asset_class="us_equity"
    )

    symbols = sorted({
        a["symbol"]
        for a in assets
        if a.get("exchange") in ("NASDAQ", "NYSE")
    })

    if not symbols:
        raise RuntimeError("Empty stock universe")

    return symbols


def get_bars(symbols, start, end):
    result = {}
    token = None

    while True:
        params = {
            "symbols": ",".join(symbols),
            "timeframe": "1Day",
            "start": start,
            "end": end,
            "adjustment": "split",
            "feed": FEED,
            "limit": 10000
        }

        if token:
            params["page_token"] = token

        data = api(
            DATA, "stocks/bars", **params
        )

        for ticker, bars in data.get("bars", {}).items():
            result.setdefault(ticker, []).extend(bars)

        token = data.get("next_page_token")

        if not token:
            break

        time.sleep(0.35)

    return result


def analyze(ticker, bars, cutoff):
    bars = sorted(
        bars, key=lambda x: x["t"]
    )

    events = []
    controls = []

    for i in range(20, len(bars)):
        today = bars[i]
        previous = bars[i - 1]
        history = bars[i - 20:i]

        date = datetime.fromisoformat(
            today["t"].replace("Z", "+00:00")
        ).astimezone(ET).date().isoformat()

        if date < cutoff:
            continue

        price = previous["c"]

        if not 0.10 <= price <= 5.00:
            continue

        avg_volume = median(
            b["v"] for b in history
        )

        if avg_volume <= 0:
            continue

        high_gain = (
            today["h"] / price - 1
        ) * 100

        close_gain = (
            today["c"] / price - 1
        ) * 100

        low_gain = (
            today["l"] / price - 1
        ) * 100

        pre5 = bars[i - 5:i]

        if pre5[0]["c"] <= 0:
            continue

        pre5_gain = (
            price / pre5[0]["c"] - 1
        ) * 100

        pre5_volume = median(
            b["v"] for b in pre5
        )

        pre20_high = max(
            b["h"] for b in history
        )

        pre20_low = min(
            b["l"] for b in history
        )

        if pre20_high <= 0:
            continue

        row = {
            "ticker": ticker,
            "date": date,
            "previous_close": price,
            "open": today["o"],
            "high": today["h"],
            "low": today["l"],
            "close": today["c"],
            "high_gain_pct": round(high_gain, 2),
            "close_gain_pct": round(close_gain, 2),
            "low_gain_pct": round(low_gain, 2),
            "event_volume": today["v"],
            "event_rvol": round(
                today["v"] / avg_volume, 2
            ),
            "pre_event": {
                "price": price,
                "median_volume_20d": avg_volume,
                "return_5d_pct": round(
                    pre5_gain, 2
                ),
                "volume_ratio_5d": round(
                    pre5_volume / avg_volume, 2
                ),
                "high_20d": pre20_high,
                "low_20d": pre20_low,
                "drawdown_20d_pct": round(
                    (price / pre20_high - 1) * 100,
                    2
                )
            },
            "cause": "UNVERIFIED",
            "sec_review": "PENDING"
        }

        if high_gain >= 30:
            row["label"] = (
                "SURGE_100" if high_gain >= 100
                else "SURGE_50" if high_gain >= 50
                else "SURGE_30"
            )

            events.append(row)

        else:
            row["label"] = "NON_SURGE"
            controls.append(row)

    return events, controls


def main():
    now = datetime.now(ET)

    end = now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0
    )

    start = end - timedelta(days=DAYS + 45)

    cutoff = (
        end - timedelta(days=DAYS)
    ).date().isoformat()

    print(
        "Connecting to Alpaca Paper API",
        flush=True
    )

    symbols = universe()

    events = []
    controls = []
    errors = []
    received_symbols = set()

    print(
        "Authentication successful",
        flush=True
    )

    print(
        "Universe:", len(symbols),
        flush=True
    )

    for i in range(0, len(symbols), BATCH):
        batch = symbols[i:i + BATCH]

        try:
            data = get_bars(
                batch,
                start.isoformat(),
                end.isoformat()
            )

            received_symbols.update(
                ticker
                for ticker, bars in data.items()
                if bars
            )

            for ticker, bars in data.items():
                a, b = analyze(
                    ticker, bars, cutoff
                )

                events.extend(a)
                controls.extend(b)

        except Exception as e:
            errors.append({
                "symbols": batch,
                "error": str(e)
            })

        print(
            f"{min(i+BATCH, len(symbols))}"
            f"/{len(symbols)} "
            f"surges={len(events)} "
            f"errors={len(errors)}",
            flush=True
        )

        time.sleep(0.5)

    events.sort(
        key=lambda x: (
            x["date"],
            x["high_gain_pct"]
        ),
        reverse=True
    )

    missing_symbols = sorted(
        set(symbols) - received_symbols
    )

    report = {
        "generated_at": now.isoformat(),
        "feed": FEED,
        "days": DAYS,
        "universe_size": len(symbols),
        "received_symbols": len(received_symbols),
        "missing_symbols": missing_symbols,
        "surge_count": len(events),
        "unique_tickers": len({
            x["ticker"] for x in events
        }),
        "control_count": len(controls),
        "errors": errors,
        "complete": (
            not errors
            and not missing_symbols
        ),
        "events": events
    }

    Path("surge_history.json").write_text(
        json.dumps(
            report,
            indent=2,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )

    with open(
        "surge_controls.jsonl",
        "w",
        encoding="utf-8"
    ) as f:
        for row in controls:
            f.write(
                json.dumps(row) + "\n"
            )

    print("SURGE HISTORY FINISHED")
    print("Surges:", len(events))
    print("Controls:", len(controls))
    print("Missing symbols:", len(missing_symbols))
    print("Errors:", len(errors))

    if errors:
        raise RuntimeError(
            "Incomplete market data"
        )

    if not received_symbols:
        raise RuntimeError(
            "No historical data received"
        )


if __name__ == "__main__":
    main()
