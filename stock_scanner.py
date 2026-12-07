import os
import json
import re
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone
from statistics import mean

API_KEY = os.environ["ALPACA_API_KEY"]
SECRET_KEY = os.environ["ALPACA_SECRET_KEY"]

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

def main():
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

    for i in range(0, len(symbols), 100):
        batch = symbols[i:i+100]

        data = market_data("snapshots", {
            "symbols": ",".join(batch),
            "feed": "iex"
        })

        for symbol in batch:
            s = data.get(symbol) or {}
            trade = s.get("latestTrade") or {}
            daily = s.get("dailyBar") or {}
            prev = s.get("prevDailyBar") or {}

            price = trade.get("p")
            previous = prev.get("c")

            if not price or not previous:
                missing += 1
                continue

            if not 0.10 <= price <= 5:
                continue

            vwap = daily.get("vw")

            candidates[symbol] = {
                "symbol": symbol,
                "price": price,
                "change_pct": round(
                    (price / previous - 1) * 100, 2
                ),
                "volume": daily.get("v"),
                "vwap": vwap,
                "vwap_gap_pct": round(
                    (price / vwap - 1) * 100, 2
                ) if vwap else None,
                "trade_time": trade.get("t"),
                "bar_time": daily.get("t"),
                "feed": "iex"
            }

    print("PRICE MATCHES:", len(candidates))
    print("MISSING DATA:", missing)

    start = (
        datetime.now(timezone.utc)
        - timedelta(days=45)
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
            "feed": "iex",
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
            bar_time = row["bar_time"]

            if not bar_time or row["volume"] is None:
                rvol_missing += 1
                continue

            bars = sorted(
                history.get(symbol, []),
                key=lambda b: b["t"]
            )

            volumes = [
                b["v"] for b in bars
                if b["t"][:10] < bar_time[:10]
            ][-20:]

            if len(volumes) < 20:
                rvol_missing += 1
                continue

            average = mean(volumes)

            if average <= 0:
                rvol_missing += 1
                continue

            rvol = row["volume"] / average

            row["average_volume_20d"] = round(average)
            row["rvol"] = round(rvol, 2)

            level = 0

            for threshold in [2, 3, 5, 10, 30, 50]:
                if rvol >= threshold:
                    level = threshold

            row["rvol_level"] = level

            if (
                rvol >= 3
                and -10 <= row["change_pct"] <= 10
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

    print("RVOL VERIFIED:", len(results))
    print("RVOL MISSING:", rvol_missing)

    print("=== RVOL TOP 30 ===")

    for row in results[:30]:
        print(json.dumps(row))

    print("=== PRE BREAKOUT WATCH ===")

    for row in results:
        if row["signal"] == "PRE_BREAKOUT_WATCH":
            print(json.dumps(row))

if __name__ == "__main__":
    main()
