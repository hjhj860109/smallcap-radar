import os
import json
import urllib.request

API_KEY = os.environ["ALPACA_API_KEY"]
SECRET_KEY = os.environ["ALPACA_SECRET_KEY"]

BASE_URL = "https://data.alpaca.markets"

def get_data(path):
    request = urllib.request.Request(
        BASE_URL + path,
        headers={
            "APCA-API-KEY-ID": API_KEY,
            "APCA-API-SECRET-KEY": SECRET_KEY
        }
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)

def main():
    symbols = "AAPL,TSLA"
    data = get_data(
        "/v2/stocks/snapshots?symbols="
        + symbols + "&feed=iex"
    )

    if not data:
        raise RuntimeError("No market data received")

    print(json.dumps(data, indent=2))
    print("MARKET DATA TEST SUCCESS")

if __name__ == "__main__":
    main()
