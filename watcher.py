import json
import os
import urllib.request
from datetime import datetime, timezone

CONFIG_PATH = "config.json"
STATE_PATH = "state.json"
LOG_PATH = "alerts.json"
MAX_LOGS = 100


def fetch_klines(symbol: str, interval: str, limit: int = 40):
    url = f"https://data-api.binance.vision/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = json.loads(resp.read().decode())
    # Exclude raw[-1] (still forming); use closed candles only
    closed = raw[:-1]
    return [
        {
            "open_time": c[0],
            "close_time": c[6],
            "open": float(c[1]),
            "high": float(c[2]),
            "low": float(c[3]),
            "close": float(c[4]),
        }
        for c in closed
    ]


def get_structure_trend(candles, lookback: int = 10) -> str:
    """Pure HH/HL vs LH/LL structure using split halves of lookback window."""
    if len(candles) < lookback * 2:
        return "NEUTRAL"
    prev_win = candles[-(lookback * 2) : -lookback]
    curr_win = candles[-lookback:]

    prev_high = max(c["high"] for c in prev_win)
    prev_low = min(c["low"] for c in prev_win)
    curr_high = max(c["high"] for c in curr_win)
    curr_low = min(c["low"] for c in curr_win)

    if curr_high > prev_high and curr_low > prev_low:
        return "UPTREND"
    if curr_high < prev_high and curr_low < prev_low:
        return "DOWNTREND"
    return "NEUTRAL"


def is_bullish(c) -> bool:
    return c["close"] > c["open"]


def is_bearish(c) -> bool:
    return c["close"] < c["open"]


def check_pattern_1(candles, cfg):
    """Rejection wick candle (i-1) + confirmed directional close (i)."""
    prev_c = candles[-2]
    curr_c = candles[-1]
    rng = prev_c["high"] - prev_c["low"]
    if rng <= 0:
        return None

    body = abs(prev_c["close"] - prev_c["open"])
    upper_wick = prev_c["high"] - max(prev_c["open"], prev_c["close"])
    lower_wick = min(prev_c["open"], prev_c["close"]) - prev_c["low"]

    small_body = body <= cfg["max_body_ratio"] * rng
    if not small_body:
        return None

    # Bullish rejection (long lower wick) + green confirmation close
    if (
        lower_wick >= cfg["min_wick_to_body"] * max(body, 1e-9)
        and lower_wick >= cfg["min_wick_to_range"] * rng
        and is_bullish(curr_c)
        and curr_c["close"] > max(prev_c["open"], prev_c["close"])
    ):
        return ("P1_BULL", "Bullish Rejection Shift")

    # Bearish rejection (long upper wick) + red confirmation close
    if (
        upper_wick >= cfg["min_wick_to_body"] * max(body, 1e-9)
        and upper_wick >= cfg["min_wick_to_range"] * rng
        and is_bearish(curr_c)
        and curr_c["close"] < min(prev_c["open"], prev_c["close"])
    ):
        return ("P1_BEAR", "Bearish Rejection Shift")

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


def send_push(topic: str, title: str, message: str):
    url = f"https://ntfy.sh/{topic}"
    req = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        headers={
            "Title": title,
            "Priority": "high",
            "Tags": "bell",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as _:
        pass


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

    timeframes = config["timeframes"] if config.get("enable_multi_tf") else [config["timeframes"][0]]
    lookback = config.get("structure_lookback", 10)
    topic = config["ntfy_topic"]

    new_alerts = []

    for symbol in config["watchlist"]:
        for tf in timeframes:
            key = f"{symbol}_{tf}"
            try:
                candles = fetch_klines(symbol, tf, limit=max(40, lookback * 2 + 10))
            except Exception as e:
                print(f"Error fetching {key}: {e}")
                continue

            last_closed = candles[-1]
            candle_id = str(last_closed["open_time"])
            if state.get(key) == candle_id:
                continue  # Already evaluated this closed candle

            trend = get_structure_trend(candles[:-1], lookback)
            signals = []

            if config["pattern1"]["enabled"]:
                p1 = check_pattern_1(candles, config["pattern1"])
                if p1:
                    signals.append(p1)

            if config["pattern2"]["enabled"]:
                p2 = check_pattern_2(candles, config["pattern2"])
                if p2:
                    signals.append(p2)

            if signals:
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                for code, label in signals:
                    context_type = (
                        "Reversal"
                        if (trend == "UPTREND" and "BEAR" in code) or (trend == "DOWNTREND" and "BULL" in code)
                        else "Continuation"
                    )
                    # Neutral notification text without chart clutter
                    entry = {
                        "id": f"{candle_id}_{tf}_{code}",
                        "timestamp": ts,
                        "timeframe": tf,
                        "pattern": label,
                        "direction": "BULL" if "BULL" in code else "BEAR",
                        "context": context_type,
                        "structure": trend,
                        "close": round(last_closed["close"], 4),
                    }
                    new_alerts.append(entry)
                    logs.insert(0, entry)
                    send_push(
                        topic=topic,
                        title=f"Signal Triggered ({tf})",
                        message=f"{label} • {context_type} • Close: {entry['close']}",
                    )

            state[key] = candle_id

    if new_alerts:
        logs = logs[:MAX_LOGS]
        save_json(LOG_PATH, logs)
    save_json(STATE_PATH, state)


if __name__ == "__main__":
    main()
