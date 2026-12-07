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
ET = ZoneInfo("America/New_York")

MIN_PRICE = 0.10
MAX_PRICE = 5.00
MIN_VOLUME = 10000
MIN_DOLLAR_VOLUME = 10000
MIN_RVOL = 3
MAX_CHANGE = 10
MAX_VWAP_GAP = 5
EARLY_RVOL = 1.5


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
        [x for x in calendar
         if x["date"] < now.date().isoformat()
         or now.hour >= 4],
        key=lambda x: x["date"]
    )

    if len(sessions) < 2:
        raise RuntimeError("Calendar unavailable")

    return sessions[-1], sessions[-2]


def scan_acceleration(symbol, session, market_close):
    now = datetime.now(ET)

    start = datetime.fromisoformat(
        session
    ).replace(tzinfo=ET, hour=4)

    regular_open = start.replace(hour=9, minute=30)

    close_hour, close_minute = map(
        int, market_close.split(":")[:2]
    )

    regular_close = start.replace(
        hour=close_hour,
        minute=close_minute
    )

    after_close = start.replace(hour=20)

    end = min(now, after_close)
    end = end.replace(second=0, microsecond=0)

    if end <= regular_open:
        phase = "PRE_MARKET"
        phase_start = start
    elif end <= regular_close:
        phase = "REGULAR"
        phase_start = regular_open
    else:
        phase = "AFTER_HOURS"
        phase_start = regular_close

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

    result = {
        "symbol": symbol,
        "feed": FEED,
        "session_date": session,
        "session_phase": phase,
        "scan_end": end.isoformat()
    }

    if not bars:
        result["status"] = "INSUFFICIENT_DATA"
        return result

    last_bar = parse_time(bars[-1]["t"])

    result["last_bar_time"] = last_bar.isoformat()

    age = (
        end - last_bar
    ).total_seconds() / 60

    result["bar_age_minutes"] = round(age, 2)

    if age > 5:
        result["status"] = "STALE_MINUTE_DATA"
        return result

    bars = [
        b for b in bars
        if parse_time(b["t"]) >= phase_start
    ]

    if end - phase_start < timedelta(minutes=30):
        result["status"] = "SESSION_TOO_SHORT"
        return result

    if len(bars) < 2:
        result["status"] = "INSUFFICIENT_DATA"
        return result

    def window(minutes, offset=0):
        right = end - timedelta(minutes=offset)
        left = right - timedelta(minutes=minutes)

        return [
            b for b in bars
            if left <= parse_time(b["t"]) < right
        ]

    def volume(items):
        return sum(b["v"] for b in items)

    def turnover(items):
        return sum(
            b["v"] * b.get("vw", b["c"])
            for b in items
        )

    def ratio(a, b):
        return round(a / b, 2) if b > 0 else None

    result["status"] = "OK"

    for n in [1, 5, 15]:
        recent = window(n)
        previous = window(n, n)

        result[f"volume_{n}m"] = volume(recent)
        result[f"previous_volume_{n}m"] = volume(previous)

        result[f"bars_{n}m"] = len(recent)

        result[f"acceleration_{n}m"] = ratio(
            volume(recent), volume(previous)
        )

        result[f"dollar_volume_{n}m"] = round(
            turnover(recent), 2
        )

        result[f"dollar_acceleration_{n}m"] = ratio(
            turnover(recent), turnover(previous)
        )

    recent = window(15)
    previous = window(15, 15)

    if len(recent) < 3 or len(previous) < 3:
        result["status"] = "INSUFFICIENT_BARS"
        return result

    price = recent[-1]["c"]

    change = (
        price / recent[0]["o"] - 1
    ) * 100

    high = max(b["h"] for b in recent)
    low = min(b["l"] for b in recent)

    previous_high = max(b["h"] for b in previous)
    previous_low = min(b["l"] for b in previous)

    price_range = (high / low - 1) * 100
    previous_range = (
        previous_high / previous_low - 1
    ) * 100

    result["price_change_15m"] = round(change, 2)
    result["price_range_15m"] = round(price_range, 2)

    result["previous_price_range_15m"] = round(
        previous_range, 2
    )

    result["low_defense"] = low >= previous_low

    result["price_compression"] = (
        price_range <= previous_range
    )

    result["minute_price"] = price

    session_volume = volume(bars)

    session_vwap = (
        turnover(bars) / session_volume
        if session_volume > 0 else None
    )

    result["session_vwap"] = (
        round(session_vwap, 6)
        if session_vwap else None
    )

    result["session_vwap_gap_pct"] = (
        round((price / session_vwap - 1) * 100, 2)
        if session_vwap else None
    )

    result["above_session_vwap"] = (
        price >= session_vwap
        if session_vwap else False
    )

    older_bars = [
        b for b in bars
        if parse_time(b["t"])
        < end - timedelta(minutes=15)
    ]

    older_volume = volume(older_bars)

    older_vwap = (
        turnover(older_bars) / older_volume
        if older_volume > 0 else None
    )

    result["vwap_recovery"] = bool(
        older_vwap
        and session_vwap
        and recent[0]["o"] < older_vwap
        and price >= session_vwap
    )

    v1 = volume(window(5))
    v2 = volume(window(5, 5))
    v3 = volume(window(5, 10))

    result["volume_persistence"] = (
        v1 >= v2 >= v3 and v1 > 0
    )

    result["close_window"] = (
        phase == "REGULAR"
        and timedelta(0)
        <= regular_close - end
        <= timedelta(minutes=15)
    )

    acceleration = result["acceleration_5m"] or 0
    acceleration15 = result["acceleration_15m"] or 0

    dollar_acceleration = (
        result["dollar_acceleration_5m"] or 0
    )

    volume_first = (
        acceleration >= 2
        and abs(change) <= 3
        and result["volume_5m"] >= 1000
    )

    score = 0

    if acceleration >= 2:
        score += 20

    if acceleration15 >= 1.5:
        score += 15

    if dollar_acceleration >= 2:
        score += 15

    if abs(change) <= 2:
        score += 10

    if price_range <= 3:
        score += 10

    if result["low_defense"]:
        score += 10

    if result["price_compression"]:
        score += 5

    if result["volume_persistence"]:
        score += 5

    if result["above_session_vwap"]:
        score += 5

    if result["vwap_recovery"]:
        score += 5

    result["accumulation_score"] = score

    if (
        volume_first
        and score >= 70
        and price_range <= 3
        and result["low_defense"]
        and result["dollar_volume_5m"] >= 2000
    ):
        result["signal"] = "QUIET_ACCUMULATION_WATCH"

    elif volume_first:
        result["signal"] = "VOLUME_FIRST_WATCH"

    else:
        result["signal"] = "NO_ACCELERATION_SIGNAL"

    if result["close_window"]:
        result["warning"] = "CLOSING_VOLUME_EFFECT"

    return result


def main():
    session_info, previous_info = latest_session()

    session = session_info["date"]
    previous_session = previous_info["date"]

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

            elif rvol >= EARLY_RVOL:
                row["signal"] = "EARLY_VOLUME_WATCH"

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

    early = [
        row for row in results
        if row["rvol"] >= EARLY_RVOL
        and abs(row["change_pct"]) <= MAX_CHANGE
        and abs(row["vwap_gap_pct"]) <= 8
    ]

    print("RVOL VERIFIED:", len(results))
    print("RVOL MISSING:", rvol_missing)
    print("PRE BREAKOUT COUNT:", len(breakout))
    print("EARLY SCAN COUNT:", len(early))

    print("=== RVOL TOP 30 ===")

    for row in results[:30]:
        print(json.dumps(row))

    print("=== PRE BREAKOUT WATCH ===")

    for row in breakout:
        print(json.dumps(row))

    print("=== VOLUME ACCELERATION WATCH ===")

    volume_first = []
    accumulation = []
    skipped = 0

    for row in early:
        try:
            result = scan_acceleration(
                row["symbol"],
                session,
                session_info["close"]
            )

            result["price"] = row["price"]
            result["rvol"] = row["rvol"]
            result["daily_vwap"] = row["vwap"]

            print(json.dumps(result))

            if result.get("status") != "OK":
                skipped += 1

            if result.get("signal") in [
                "VOLUME_FIRST_WATCH",
                "QUIET_ACCUMULATION_WATCH"
            ]:
                volume_first.append(result)

            if result.get("signal") == \
                    "QUIET_ACCUMULATION_WATCH":
                accumulation.append(result)

        except Exception as error:
            skipped += 1

            print(json.dumps({
                "symbol": row["symbol"],
                "status": "ERROR",
                "reason": str(error)
            }))

    print("MINUTE SCAN SKIPPED:", skipped)

    print("=== VOLUME FIRST CANDIDATES ===")
    print("VOLUME FIRST COUNT:", len(volume_first))

    for row in volume_first:
        print(json.dumps(row))

    accumulation.sort(
        key=lambda x: x["accumulation_score"],
        reverse=True
    )

    print("=== QUIET ACCUMULATION TOP 10 ===")
    print("ACCUMULATION COUNT:", len(accumulation))

    for row in accumulation[:10]:
        print(json.dumps(row))

    if not accumulation:
        print("NO QUALIFIED ACCUMULATION SIGNALS")


if __name__ == "__main__":
    main()
