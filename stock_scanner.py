import os
import json
import re
import urllib.request
import urllib.parse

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

        name = a["name"].lower()

        if re.search(
            r"\b(warrants?|units?|preferred|rights?|etf|etn)\b",
            name
        ):
            continue

        symbols.append(a["symbol"])

    print("FILTERED STOCKS:", len(symbols))

    results = []
    missing = 0

    for i in range(0, len(symbols), 100):
        batch = symbols[i:i+100]

        query = urllib.parse.urlencode({
            "symbols": ",".join(batch),
            "feed": "iex"
        })

        data = get_data(
            "https://data.alpaca.markets"
            "/v2/stocks/snapshots?" + query
        )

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

            change = (price / previous - 1) * 100
            vwap = daily.get("vw")

            results.append({
                "symbol": symbol,
                "price": price,
                "change_pct": round(change, 2),
                "volume": daily.get("v"),
                "vwap": vwap,
                "vwap_gap_pct": round(
                    (price / vwap - 1) * 100, 2
                ) if vwap else None,
                "trade_time": trade.get("t"),
                "bar_time": daily.get("t"),
                "feed": "iex"
            })

    results.sort(
        key=lambda x: x["volume"] or 0,
        reverse=True
    )

    print("PRICE FILTER MATCHES:", len(results))
    print("MISSING DATA:", missing)

    for stock in results[:50]:
        print(json.dumps(stock))

if __name__ == "__main__":
    main()
