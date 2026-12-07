import os
import json
import re
import urllib.request
import urllib.parse
from datetime import datetime, timedelta
from statistics import mean
from zoneinfo import ZoneInfo

API_KEY = os.environ["ALPACA_API_KEY"]
SECRET_KEY = os.environ["ALPACA_SECRET_KEY"]

FEED = "iex"
MIN_PRICE = 0.10
MAX_PRICE = 5.00
MIN_VOLUME = 10000
MIN_DOLLAR_VOLUME = 10000
MIN_RVOL = 3
MAX_CHANGE = 10
MAX_VWAP_GAP = 5

ET = ZoneInfo("America/New_York")


def get_data(url):
    request = urllib.request.Request(
        url,
        headers={
            "APCA-API-KEY-ID": API_KEY,
            "APCA-API-SECRET-KEY": SECRET_KEY
        }
    )
    with urllib.request.urlopen(
        request, timeout=60
    ) as response:
        return json.load(response)


def market_data(path, params):
    return get_data(
        "https://data.alpaca.markets/v2/stocks/"
        + path + "?"
        + urllib.parse.urlencode(params)
    )


def parse_time(value):
    if not value:
        return None

    return datetime.fromisoformat(
        value.replace("Z", "+00:00")
    ).astimezone(ET)


def latest_session():
    now = datetime.now(ET)

    params = {
        "start": (
            now.date() - timedelta(days=15)
        ).isoformat(),
        "end": now.date().isoformat()
    }

    calendar = get_data(
        "https://paper-api.alpaca.markets/v2/calendar?"
        + urllib.parse.urlencode(params)
    )

    sessions = sorted(
        x["date"] for x in calendar
        if x["date"] < now.date().isoformat()
        or now.hour >= 4
    )

    if len(sessions) < 2:
        raise RuntimeError("Calendar unavailable")

    return sessions[-1], sessions[-2]


def scan_acceleration(symbol, session):
    start = datetime.fromisoformat(
        session
    ).replace(tzinfo=ET, hour=4)

    end = min(
        start.replace(hour=20),
        datetime.now(ET)
    )

    data = market_data("bars", {
        "symbols": symbol,
        "timeframe": "1Min",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "feed": FEED,
        "limit": 10000
    })

    bars = (data.get("bars") or {}).get(
        symbol, []
    )

    bars = sorted(
        [
            b for b in bars
            if parse_time(b["t"])
            + timedelta(minutes=1) <= end
        ],
        key=lambda b: b["t"]
    )

    if len(bars) < 2:
        return {
            "symbol": symbol,
            "status": "INSUFFICIENT_DATA"
        }

    last_bar = parse_time(bars[-1]["t"])

    def window(minutes, offset=0):
        right = last_bar - timedelta(minutes=offset)
        left = right - timedelta(minutes=minutes)

        return [
            b for b in bars
            if left < parse_time(b["t"]) <= right
        ]

    result = {
        "symbol": symbol,
        "feed": FEED,
        "session_date": session,
        "last_bar_time": last_bar.isoformat(),
        "status": "OK"
    }

    for n in [1, 5, 15]:
        recent = window(n)
        previous = window(n, n)

        current_volume = sum(
            b["v"] for b in recent
        )

        previous_volume = sum(
            b["v"] for b in previous
        )

        result[f"volume_{n}m"] = current_volume
        result[f"previous_volume_{n}m"] = previous_volume
        result[f"bars_{n}m"] = len(recent)

        result[f"acceleration_{n}m"] = (
            round(
                current_volume / previous_volume,
                2
            )
            if previous_volume > 0
            else None
        )

    recent = window(15)

    if len(recent) < 2:
        result["status"] = "INSUFFICIENT_DATA"
        return result

    change = (
        recent[-1]["c"] / recent[0]["o"] - 1
    ) * 100

    result["price_change_15m"] = round(
        change, 2
    )

    acceleration = result["acceleration_5m"]

    if (
        acceleration is not None
        and acceleration >= 2
        and abs(change) <= 3
        and result["volume_5m"] >= 1000
    ):
        result["signal"] = "VOLUME_FIRST_WATCH"
    else:
        result["signal"] = "NO_ACCELERATION_SIGNAL"

    return result


def main():
    session, previous_session = latest_session()

    print("SCAN TIME ET:", datetime.now(ET).isoformat())
    print("TARGET SESSION:", session)
    print("PREVIOUS SESSION:", previous_session)
    print("DATA FEED:", FEED)
    print("RVOL BASIS: 20 historical daily bars")

    assets = get_data(
        "https://paper-api.alpaca.markets"
        "/v2/assets?status=active"
        "&asset_class=us_equity"
    )

    symbols = []

    for a in assets:
        if a["exchange"] not in ["NASDAQ", "NYSE"]:
            continue

        if not a.get("tradable"):
            continue

        if re.search(
            r"\b(warrants?|units?|preferred|rights?|etf|etn)\b",
            a["name"].lower()
        ):
            continue

        symbols.append(a["symbol"])

    print("FILTERED STOCKS:", len(symbols))

    candidates = {}
    missing = 0
    stale = 0
    low_volume = 0
    low_dollar_volume = 0
    price_matches = 0

    for i in range(0, len(symbols), 100):
        batch = symbols[i:i+100]

        data = market_data("snapshots", {
            "symbols": ",".join(batch),
            "feed": FEED
        })

        for symbol in batch:
            s = data.get(symbol) or {}
            trade = s.get("latestTrade") or {}
            daily = s.get("dailyBar") or {}
            prev = s.get("prevDailyBar") or {}

            price = trade.get("p")
            previous = prev.get("c")
            volume = daily.get("v")
            vwap = daily.get("vw")

            trade_time = parse_time(trade.get("t"))
            bar_time = parse_time(daily.get("t"))
            prev_time = parse_time(prev.get("t"))

            if (
                not price
                or not previous
                or volume is None
                or not trade_time
                or not bar_time
                or not prev_time
            ):
                missing += 1
                continue

            if not MIN_PRICE <= price <= MAX_PRICE:
                continue

            price_matches += 1

            if (
                trade_time.date().isoformat() != session
                or bar_time.date().isoformat() != session
                or prev_time.date().isoformat()
                != previous_session
            ):
                stale += 1
                continue

            if volume < MIN_VOLUME:
                low_volume += 1
                continue

            if not vwap or vwap <= 0:
                missing += 1
                continue

            dollar_volume = volume * vwap

            if dollar_volume < MIN_DOLLAR_VOLUME:
                low_dollar_volume += 1
                continue

            candidates[symbol] = {
                "symbol": symbol,
                "price": price,
                "change_pct": round(
                    (price / previous - 1) * 100, 2
                ),
                "volume": volume,
                "dollar_volume_est": round(
                    dollar_volume, 2
                ),
                "vwap": vwap,
                "vwap_gap_pct": round(
                    (price / vwap - 1) * 100, 2
                ),
                "trade_time": trade.get("t"),
                "bar_time": daily.get("t"),
                "session_date": session,
                "feed": FEED
            }

    print("PRICE MATCHES:", price_matches)
    print("MISSING DATA:", missing)
    print("STALE DATA EXCLUDED:", stale)
    print("LOW VOLUME EXCLUDED:", low_volume)
    print("LOW DOLLAR VOLUME EXCLUDED:",
          low_dollar_volume)
    print("LIQUIDITY MATCHES:", len(candidates))

    start = (
        datetime.fromisoformat(session)
        .replace(tzinfo=ET)
        - timedelta(days=60)
    ).isoformat()

    results = []
    rvol_missing = 0
    selected = list(candidates)

    for i in range(0, len(selected), 100):
        batch = selected[i:i+100]

        params = {
            "symbols": ",".join(batch),
            "timeframe": "1Day",
            "start": start,
            "feed": FEED,
            "adjustment": "split",
            "limit": 10000
        }

        history = {}

        while True:
            data = market_data("bars", params)

            for symbol, bars in (
                data.get("bars") or {}
            ).items():
                history.setdefault(
                    symbol, []
                ).extend(bars)

            token = data.get("next_page_token")

            if not token:
                break

            params["page_token"] = token

        for symbol in batch:
            row = candidates[symbol]

            bars = sorted(
                history.get(symbol, []),
                key=lambda b: b["t"]
            )

            volumes = [
                b["v"] for b in bars
                if parse_time(b["t"])
                .date().isoformat() < session
            ][-20:]

            if len(volumes) < 20:
                rvol_missing += 1
                continue

            average = mean(volumes)

            if average <= 0:
                rvol_missing += 1
                continue

            rvol = row["volume"] / average

            row["average_volume_20d"] = round(
                average, 2
            )
            row["rvol"] = round(rvol, 2)

            level = 0

            for threshold in [2, 3, 5, 10, 30, 50]:
                if rvol >= threshold:
                    level = threshold

            row["rvol_level"] = level

            if row["change_pct"] > MAX_CHANGE:
                row["signal"] = "ALREADY_SURGED"

            elif row["change_pct"] < -MAX_CHANGE:
                row["signal"] = "OVERSOLD_WATCH"

            elif (
                rvol >= MIN_RVOL
                and abs(row["vwap_gap_pct"])
                <= MAX_VWAP_GAP
            ):
                row["signal"] = "PRE_BREAKOUT_WATCH"

            elif rvol >= 2:
                row["signal"] = "VOLUME_WATCH"

            else:
                row["signal"] = "NORMAL"

            results.append(row)

    results.sort(
        key=lambda x: x["rvol"],
        reverse=True
    )

    breakout = [
        row for row in results
        if row["signal"] == "PRE_BREAKOUT_WATCH"
    ]

    print("RVOL VERIFIED:", len(results))
    print("RVOL MISSING:", rvol_missing)
    print("PRE BREAKOUT COUNT:", len(breakout))

    print("=== RVOL TOP 30 ===")

    for row in results[:30]:
        print(json.dumps(row))

    print("=== PRE BREAKOUT WATCH ===")

    for row in breakout:
        print(json.dumps(row))

    if not breakout:
        print("NO QUALIFIED SIGNALS")

    print("=== VOLUME ACCELERATION WATCH ===")

    volume_first = []

    for row in breakout:
        try:
            result = scan_acceleration(
                row["symbol"], session
            )

            result["price"] = row["price"]
            result["rvol"] = row["rvol"]
            result["vwap"] = row["vwap"]

            print(json.dumps(result))

            if result.get("signal") == "VOLUME_FIRST_WATCH":
                volume_first.append(result)

        except Exception as error:
            print(json.dumps({
                "symbol": row["symbol"],
                "status": "ERROR",
                "reason": str(error)
            }))

    print("=== VOLUME FIRST CANDIDATES ===")
    print("VOLUME FIRST COUNT:", len(volume_first))

    for row in volume_first:
        print(json.dumps(row))

    if not volume_first:
        print("NO VOLUME FIRST SIGNALS")


if __name__ == "__main__":
    main()
