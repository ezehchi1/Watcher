import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote as url_quote

CONFIG_PATH = "config.json"
STATE_PATH = "state.json"
LOG_PATH = "alerts.json"
MAX_LOGS = 100
TIMEFRAME = "5m"
POLL_INTERVAL_SECONDS = 5 * 60

BINANCE_SYMBOLS = {
    "BTCUSD": "BTCUSDT",
    "ETHUSD": "ETHUSDT",
    "XRPUSD": "XRPUSDT",
    "BNBUSD": "BNBUSDT",
    "SOLUSD": "SOLUSDT",
    "ADAUSD": "ADAUSDT",
    "DOGEUSD": "DOGEUSDT",
    "TRXUSD": "TRXUSDT",
    "TONUSD": "TONUSDT",
    "LINKUSD": "LINKUSDT",
    "BCHUSD": "BCHUSDT",
    "LTCUSD": "LTCUSDT",
    "AVAXUSD": "AVAXUSDT",
    "DOTUSD": "DOTUSDT",
    "SUIUSD": "SUIUSDT",
    "XLMUSD": "XLMUSDT",
    "SHIBUSD": "SHIBUSDT",
    "HBARUSD": "HBARUSDT",
    "AAVEUSD": "AAVEUSDT",
    "UNIUSD": "UNIUSDT",
    "PEPEUSD": "PEPEUSDT",
}

YAHOO_SYMBOLS = {
    "AUDJPY": "AUDJPY=X",
    "CADJPY": "CADJPY=X",
    "USDCAD": "USDCAD=X",
    "AUDCAD": "AUDCAD=X",
    "EURAUD": "EURAUD=X",
    "XAGUSD": "SI=F",
    "GBPAUD": "GBPAUD=X",
    "USDCHF": "USDCHF=X",
    "EURCAD": "EURCAD=X",
    "EURJPY": "EURJPY=X",
    "XAUUSD": "GC=F",
    "EURUSD": "EURUSD=X",
    "GBPUSD": "GBPUSD=X",
    "USDJPY": "USDJPY=X",
    "US100": "^NDX",
    "AUDUSD": "AUDUSD=X",
    "GBPJPY": "GBPJPY=X",
}


def fetch_klines(symbol: str, interval: str = TIMEFRAME, limit: int = 40):
    if interval != TIMEFRAME:
        raise ValueError(f"Only {TIMEFRAME} candles are supported")
    if symbol in BINANCE_SYMBOLS:
        return fetch_binance_klines(BINANCE_SYMBOLS[symbol], limit)
    if symbol in YAHOO_SYMBOLS:
        return fetch_yahoo_klines(YAHOO_SYMBOLS[symbol], limit)
    raise ValueError(f"Unsupported watchlist symbol: {symbol}")


def fetch_binance_klines(market_symbol: str, limit: int):
    url = (
        "https://data-api.binance.vision/api/v3/klines"
        f"?symbol={market_symbol}&interval={TIMEFRAME}&limit={limit}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = json.loads(resp.read().decode())
    # Exclude raw[-1] (still forming); use closed candles only
    closed = raw[:-1]
    return [
        {
            "open_time": c[0],
            "close_time": c[6] + 1,
            "open": float(c[1]),
            "high": float(c[2]),
            "low": float(c[3]),
            "close": float(c[4]),
        }
        for c in closed
    ]


def fetch_yahoo_klines(market_symbol: str, limit: int):
    encoded_symbol = url_quote(market_symbol, safe="=")
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded_symbol}"
        f"?range=5d&interval={TIMEFRAME}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode())

    chart = payload["chart"]
    if chart.get("error"):
        raise ValueError(f"Yahoo Finance error: {chart['error']}")
    result = chart["result"]
    if not result:
        raise ValueError(f"No Yahoo Finance data returned for {market_symbol}")

    timestamps = result[0]["timestamp"]
    quote = result[0]["indicators"]["quote"][0]
    now = int(datetime.now(timezone.utc).timestamp())
    candles = []
    for idx, timestamp in enumerate(timestamps):
        if timestamp + 300 > now:
            continue
        values = (quote["open"][idx], quote["high"][idx], quote["low"][idx], quote["close"][idx])
        if any(value is None for value in values):
            continue
        candles.append({
            "open_time": timestamp * 1000,
            "close_time": (timestamp + 300) * 1000,
            "open": float(values[0]),
            "high": float(values[1]),
            "low": float(values[2]),
            "close": float(values[3]),
        })
    return candles[-limit:]


def is_bullish(c) -> bool:
    return c["close"] > c["open"]


def is_bearish(c) -> bool:
    return c["close"] < c["open"]


def check_pattern_1(candles):
    """Alert when a same-color close first breaks the previous opposite candle's body."""
    curr_c = candles[-1]
    if is_bullish(curr_c):
        direction = "BULL"
        opposite = is_bearish
        same_direction = is_bullish
        boundary = max
        label = "Bullish Body Break"
    elif is_bearish(curr_c):
        direction = "BEAR"
        opposite = is_bullish
        same_direction = is_bearish
        boundary = min
        label = "Bearish Body Break"
    else:
        return None

    prev_idx = len(candles) - 2
    while prev_idx >= 0 and same_direction(candles[prev_idx]):
        prev_idx -= 1
    if prev_idx < 0 or not opposite(candles[prev_idx]):
        return None

    opposite_candle = candles[prev_idx]
    level = boundary(opposite_candle["open"], opposite_candle["close"])
    previous_close = candles[-2]["close"]
    if direction == "BULL":
        broke_body = curr_c["close"] > level
        already_broke = previous_close > level
    else:
        broke_body = curr_c["close"] < level
        already_broke = previous_close < level
    if broke_body and not already_broke:
        return (f"P1_{direction}", label)
    return None


def check_pattern_2(candles, cfg):
    """Confirmed candle engulfs the immediate preceding same-color pullback candle(s)."""
    curr_c = candles[-1]
    min_k = cfg["min_pullback_candles"]
    max_k = cfg["max_pullback_candles"]

    if is_bearish(curr_c):
        # Count consecutive bullish (green) pullback candles before curr_c
        pullback = []
        for idx in range(len(candles) - 2, max(-1, len(candles) - 2 - max_k), -1):
            if is_bullish(candles[idx]):
                pullback.append(candles[idx])
            else:
                break
        if len(pullback) >= min_k:
            lowest_pb_open = min(c["open"] for c in pullback)
            if curr_c["close"] < lowest_pb_open:
                return ("P2_BEAR", f"Bearish Engulfing ({len(pullback)} pullback)")

    elif is_bullish(curr_c):
        # Count consecutive bearish (red) pullback candles before curr_c
        pullback = []
        for idx in range(len(candles) - 2, max(-1, len(candles) - 2 - max_k), -1):
            if is_bearish(candles[idx]):
                pullback.append(candles[idx])
            else:
                break
        if len(pullback) >= min_k:
            highest_pb_open = max(c["open"] for c in pullback)
            if curr_c["close"] > highest_pb_open:
                return ("P2_BULL", f"Bullish Engulfing ({len(pullback)} pullback)")

    return None


def send_push(topic: str, title: str, message: str, priority: str = "high"):
    url = f"https://ntfy.sh/{topic}"
    req = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        headers={
            "Title": title,
            "Priority": priority,
            "Tags": "bell",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as _:
        pass


def send_signal_notifications(topic: str, symbol: str, direction: str, setup_completed: str):
    messages = (
        ("Got it", "Got it", "high"),
        (
            f"{symbol} {direction}",
            f"{symbol} {direction}\nSetup completed: {setup_completed}",
            "low",
        ),
    )
    for title, message, priority in messages:
        try:
            send_push(topic=topic, title=title, message=message, priority=priority)
        except Exception as e:
            print(f"Error sending {priority}-priority alert for {symbol}: {e}", flush=True)


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def main():
    config = load_json(CONFIG_PATH, {})
    state = load_json(STATE_PATH, {})
    logs = load_json(LOG_PATH, [])

    topic = config["ntfy_topic"]

    new_alerts = []
    notification_futures = []

    with ThreadPoolExecutor(max_workers=20) as executor:
        with ThreadPoolExecutor(max_workers=20) as notification_executor:
            futures = {
                executor.submit(fetch_klines, symbol, limit=40): symbol
                for symbol in config["watchlist"]
            }

            for future in as_completed(futures):
                symbol = futures[future]
                key = f"{symbol}_{TIMEFRAME}"
                try:
                    candles = future.result()
                except Exception as e:
                    print(f"Error fetching {key}: {e}")
                    continue
                if not candles:
                    print(f"Error fetching {key}: no closed candles returned")
                    continue

                last_closed = candles[-1]
                candle_id = str(last_closed["open_time"])
                if state.get(key) == candle_id:
                    continue  # Already evaluated this closed candle

                signals = []

                if config["pattern1"]["enabled"]:
                    p1 = check_pattern_1(candles)
                    if p1:
                        signals.append(p1)

                if config["pattern2"]["enabled"]:
                    p2 = check_pattern_2(candles, config["pattern2"])
                    if p2:
                        signals.append(p2)

                if signals:
                    entry = {"symbol": symbol}
                    new_alerts.append(entry)
                    logs.insert(0, entry)
                    direction = "BULL" if "BULL" in signals[0][0] else "BEAR"
                    setup_completed = datetime.fromtimestamp(
                        last_closed["close_time"] / 1000,
                        tz=timezone(timedelta(hours=1)),
                    ).strftime("%Y-%m-%d %H:%M:%S WAT")
                    notification_futures.append(
                        notification_executor.submit(
                            send_signal_notifications,
                            topic,
                            symbol,
                            direction,
                            setup_completed,
                        )
                    )

                state[key] = candle_id

        for notification_future in notification_futures:
            notification_future.result()

    if new_alerts:
        logs = logs[:MAX_LOGS]
        save_json(LOG_PATH, logs)
    save_json(STATE_PATH, state)


def run_forever():
    while True:
        try:
            main()
        except Exception as e:
            print(f"Watcher scan failed: {e}", flush=True)

        delay = POLL_INTERVAL_SECONDS - (time.time() % POLL_INTERVAL_SECONDS)
        time.sleep(delay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--loop",
        action="store_true",
        help="poll continuously every minute instead of running one scan",
    )
    args = parser.parse_args()
    if args.loop:
        run_forever()
    else:
        main()
