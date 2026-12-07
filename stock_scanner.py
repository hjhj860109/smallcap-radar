import os
import json
import urllib.request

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

    stocks = [
        asset for asset in assets
        if asset.get("tradable")
        and asset.get("exchange")
        in ["NASDAQ", "NYSE", "AMEX"]
    ]

    print("TOTAL STOCKS:", len(stocks))

    for stock in stocks[:20]:
        print(
            stock["symbol"],
            stock["name"],
            stock["exchange"]
        )

    print("STOCK UNIVERSE TEST SUCCESS")

if __name__ == "__main__":
    main()
