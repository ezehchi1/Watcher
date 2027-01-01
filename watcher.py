import argparse
from contextlib import ExitStack
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote as url_quote

CONFIG_PATH = "config.json"
STATE_PATH = "state.json"
LOG_PATH = "alerts.json"
MAX_LOGS = 100
DEFAULT_TIMEFRAME = "5m"
SUPPORTED_TIMEFRAMES = {
    "5m": 5 * 60,
    "15m": 15 * 60,
    "1h": 60 * 60,
}
POLL_INTERVAL_SECONDS = 5 * 60
CATCHUP_CANDLE_LIMIT = 1000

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


def fetch_klines(symbol: str, interval: str = DEFAULT_TIMEFRAME, limit: int = 40):
    if interval not in SUPPORTED_TIMEFRAMES:
        raise ValueError(
            f"Unsupported timeframe: {interval}; "
            f"choose from {', '.join(SUPPORTED_TIMEFRAMES)}"
        )
    if symbol in BINANCE_SYMBOLS:
        return fetch_binance_klines(BINANCE_SYMBOLS[symbol], limit, interval)
    if symbol in YAHOO_SYMBOLS:
        return fetch_yahoo_klines(YAHOO_SYMBOLS[symbol], limit, interval)
    raise ValueError(f"Unsupported watchlist symbol: {symbol}")


def fetch_binance_klines(
    market_symbol: str,
    limit: int,
    interval: str = DEFAULT_TIMEFRAME,
):
    url = (
        "https://data-api.binance.vision/api/v3/klines"
        f"?symbol={market_symbol}&interval={interval}&limit={limit}"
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


def fetch_yahoo_klines(
    market_symbol: str,
    limit: int,
    interval: str = DEFAULT_TIMEFRAME,
):
    interval_seconds = SUPPORTED_TIMEFRAMES[interval]
    range_period = "5d" if interval == "5m" else "1mo"
    encoded_symbol = url_quote(market_symbol, safe="=")
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded_symbol}"
        f"?range={range_period}&interval={interval}"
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
        if timestamp + interval_seconds > now:
            continue
        values = (quote["open"][idx], quote["high"][idx], quote["low"][idx], quote["close"][idx])
        if any(value is None for value in values):
            continue
        candles.append({
            "open_time": timestamp * 1000,
            "close_time": (timestamp + interval_seconds) * 1000,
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


def check_pattern_1(candles, index=-1):
    """Alert when a same-color close first breaks the previous opposite candle's body."""
    current_index = index if index >= 0 else len(candles) + index
    curr_c = candles[current_index]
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

    prev_idx = current_index - 1
    while prev_idx >= 0 and same_direction(candles[prev_idx]):
        prev_idx -= 1
    if prev_idx < 0 or not opposite(candles[prev_idx]):
        return None

    opposite_candle = candles[prev_idx]
    level = boundary(opposite_candle["open"], opposite_candle["close"])
    previous_close = candles[current_index - 1]["close"]
    if direction == "BULL":
        broke_body = curr_c["close"] > level
        already_broke = previous_close > level
    else:
        broke_body = curr_c["close"] < level
        already_broke = previous_close < level
    if broke_body and not already_broke:
        return (f"P1_{direction}", label)
    return None


def check_pattern_2(candles, cfg, index=-1):
    """Confirmed candle engulfs the immediate preceding same-color pullback candle(s)."""
    current_index = index if index >= 0 else len(candles) + index
    curr_c = candles[current_index]
    min_k = cfg["min_pullback_candles"]
    max_k = cfg["max_pullback_candles"]

    if is_bearish(curr_c):
        # Count consecutive bullish (green) pullback candles before curr_c
        pullback = []
        for idx in range(current_index - 1, max(-1, current_index - 1 - max_k), -1):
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
        for idx in range(current_index - 1, max(-1, current_index - 1 - max_k), -1):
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
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=10) as _:
                return
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 2:
                raise
            try:
                retry_after = float(e.headers.get("Retry-After", "5"))
            except (TypeError, ValueError):
                retry_after = 5 * (attempt + 1)
            if retry_after > 60:
                raise
            time.sleep(max(retry_after, 1))


def send_signal_notifications(topic: str, alert: dict) -> bool:
    symbol = alert["symbol"]
    timeframe = alert.get("timeframe", DEFAULT_TIMEFRAME)
    direction = alert["direction"]
    setup_completed = alert["setup_completed"]
    pair_timeframe = f"{symbol} {direction} ({timeframe})"
    messages = (
        ("high_sent", "Got it", "Got it", "high"),
        (
            "low_sent",
            pair_timeframe,
            f"{pair_timeframe}\nSetup completed: {setup_completed}",
            "low",
        ),
    )
    for sent_key, title, message, priority in messages:
        if alert.get(sent_key):
            continue
        try:
            send_push(topic=topic, title=title, message=message, priority=priority)
        except Exception as e:
            print(f"Error sending {priority}-priority alert for {symbol}: {e}", flush=True)
            return False
        alert[sent_key] = True
    return True


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


def process_pair(symbol, timeframe, config, previous_id, pending_alerts, topic):
    key = f"{symbol}_{timeframe}"
    try:
        candles = fetch_klines(
            symbol,
            interval=timeframe,
            limit=CATCHUP_CANDLE_LIMIT,
        )
    except Exception as e:
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "error": f"Error fetching {key}: {e}",
            "pending_alerts": pending_alerts,
        }
    if not candles:
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "error": f"Error fetching {key}: no closed candles returned",
            "pending_alerts": pending_alerts,
        }

    last_open_time = candles[-1]["open_time"]
    latest_close_time = candles[-1]["close_time"]
    age_seconds = time.time() - latest_close_time / 1000
    latest_is_fresh = 0 <= age_seconds <= SUPPORTED_TIMEFRAMES[timeframe]
    latest_alert_id = f"{symbol}_{timeframe}_{last_open_time}"
    cursor_to_save = str(last_open_time)

    for alert in pending_alerts[:]:
        if not latest_is_fresh or alert["id"] != latest_alert_id:
            print(
                f"Discarding stale pending alert for {key}: {alert['id']}",
                flush=True,
            )
            pending_alerts.remove(alert)
        elif send_signal_notifications(topic, alert):
            pending_alerts.remove(alert)

    pending_ids = {alert["id"] for alert in pending_alerts}
    skipped_count = 0
    if previous_id is None:
        has_new_candle = True
    else:
        try:
            previous_open_time = int(previous_id)
        except (TypeError, ValueError):
            return {
                "symbol": symbol,
                "timeframe": timeframe,
                "error": f"Invalid saved candle cursor for {key}: {previous_id!r}",
                "pending_alerts": pending_alerts,
            }

        has_new_candle = previous_open_time < last_open_time
        cursor_to_save = str(max(previous_open_time, last_open_time))
        if has_new_candle:
            first_unseen_index = next(
                (
                    idx
                    for idx, candle_data in enumerate(candles)
                    if candle_data["open_time"] > previous_open_time
                ),
                len(candles),
            )
            skipped_count = max(0, len(candles) - first_unseen_index - 1)
        if has_new_candle and previous_open_time < candles[0]["open_time"]:
            print(
                f"Catch-up history for {key} starts at "
                f"{candles[0]['open_time']}; older candles are unavailable",
                flush=True,
            )

    if not latest_is_fresh:
        print(
            f"Skipping stale latest candle for {key}: "
            f"{age_seconds / 60:.1f} minutes old",
            flush=True,
        )
    elif has_new_candle:
        if previous_id is not None and skipped_count:
            print(
                f"Skipping {skipped_count} older unseen candles for {key}; "
                "only the newest candle can alert",
                flush=True,
            )
    else:
        has_new_candle = False

    new_alerts = []
    if latest_is_fresh and has_new_candle and len(candles) > 1:
        last_closed = candles[-1]
        signals = []

        if config["pattern1"]["enabled"]:
            p1 = check_pattern_1(candles, len(candles) - 1)
            if p1:
                signals.append(p1)

        if config["pattern2"]["enabled"]:
            p2 = check_pattern_2(candles, config["pattern2"], len(candles) - 1)
            if p2:
                signals.append(p2)

        if signals:
            new_alerts.append({"symbol": symbol})
            direction = "BULL" if "BULL" in signals[0][0] else "BEAR"
            setup_completed = datetime.fromtimestamp(
                last_closed["close_time"] / 1000,
                tz=timezone(timedelta(hours=1)),
            ).strftime("%Y-%m-%d %H:%M:%S WAT")
            alert = {
                "id": latest_alert_id,
                "symbol": symbol,
                "timeframe": timeframe,
                "direction": direction,
                "setup_completed": setup_completed,
                "high_sent": False,
                "low_sent": False,
            }
            if alert["id"] not in pending_ids:
                pending_alerts.append(alert)
                if send_signal_notifications(topic, alert):
                    pending_alerts.remove(alert)

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "cursor": cursor_to_save,
        "new_alerts": new_alerts,
        "pending_alerts": pending_alerts,
    }


def process_symbol(symbol, timeframes, config, cursors, pending_by_timeframe, topic):
    return [
        process_pair(
            symbol,
            timeframe,
            config,
            cursors.get(timeframe),
            pending_by_timeframe.get(timeframe, []),
            topic,
        )
        for timeframe in timeframes
    ]


def main():
    config = load_json(CONFIG_PATH, {})
    state = load_json(STATE_PATH, {})
    logs = load_json(LOG_PATH, [])

    topic = config["ntfy_topic"]
    timeframes = config.get("timeframes", [DEFAULT_TIMEFRAME])
    unsupported_timeframes = set(timeframes) - set(SUPPORTED_TIMEFRAMES)
    if unsupported_timeframes:
        raise ValueError(f"Unsupported timeframes: {sorted(unsupported_timeframes)}")
    pending_by_symbol_timeframe = {}
    for alert in state.get("_pending_alerts", []):
        timeframe = alert.get("timeframe", DEFAULT_TIMEFRAME)
        if (
            alert["symbol"] not in config["watchlist"]
            or timeframe not in timeframes
        ):
            print(
                f"Discarding pending alert for unconfigured "
                f"{alert['symbol']}_{timeframe}",
                flush=True,
            )
            continue
        pending_by_symbol_timeframe.setdefault(
            (alert["symbol"], timeframe), []
        ).append(alert)

    with ExitStack() as executor_stack:
        pair_executors = {
            symbol: executor_stack.enter_context(
                ProcessPoolExecutor(max_workers=1)
            )
            for symbol in config["watchlist"]
        }
        futures = {
            pair_executors[symbol].submit(
                process_symbol,
                symbol,
                timeframes,
                config,
                {
                    timeframe: state.get(f"{symbol}_{timeframe}")
                    for timeframe in timeframes
                },
                {
                    timeframe: pending_by_symbol_timeframe.get(
                        (symbol, timeframe), []
                    )
                    for timeframe in timeframes
                },
                topic,
            ): symbol
            for symbol in config["watchlist"]
        }

        for future in as_completed(futures):
            symbol = futures[future]
            try:
                results = future.result()
            except Exception as e:
                print(f"Error processing {symbol}: {e}", flush=True)
                continue

            for result in results:
                timeframe = result["timeframe"]
                if result.get("error"):
                    print(result["error"], flush=True)
                if "cursor" in result:
                    state[f"{symbol}_{timeframe}"] = result["cursor"]

                if result.get("new_alerts"):
                    logs = result["new_alerts"] + logs
                    logs = logs[:MAX_LOGS]
                    save_json(LOG_PATH, logs)

                pending_by_symbol_timeframe[(symbol, timeframe)] = result[
                    "pending_alerts"
                ]
                state["_pending_alerts"] = [
                    alert
                    for alerts in pending_by_symbol_timeframe.values()
                    for alert in alerts
                ]
                if not state["_pending_alerts"]:
                    state.pop("_pending_alerts", None)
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
        help="poll continuously at five-minute boundaries instead of running once",
    )
    args = parser.parse_args()
    if args.loop:
        run_forever()
    else:
        main()
