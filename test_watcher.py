import json
import os
import tempfile
import unittest
from unittest.mock import mock_open, patch

import watcher


def candle(open_time, open_, high, low, close):
    return {
        "open_time": open_time,
        "close_time": open_time + 60_000,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
    }


class WatcherTests(unittest.TestCase):
    def test_fetch_klines_excludes_forming_candle(self):
        raw = [
            [1000, "10", "12", "9", "11", "100", 1060],
            [2000, "11", "13", "10", "12", "100", 2060],
        ]
        response = unittest.mock.Mock()
        response.read.return_value = json.dumps(raw).encode()
        response.__enter__ = lambda self: self
        response.__exit__ = lambda *args: None

        with patch("watcher.urllib.request.urlopen", return_value=response) as urlopen:
            result = watcher.fetch_klines("ETHUSDT", "5m", 2)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["close"], 11.0)
        request = urlopen.call_args.args[0]
        self.assertIn("data-api.binance.vision", request.full_url)

    def test_structure_trend_detects_up_and_down(self):
        up = [
            candle(i, 10, 11, 9, 10.5)
            for i in range(10)
        ] + [
            candle(i + 10, 11, 13, 10, 12)
            for i in range(10)
        ]
        down = list(reversed(up))

        self.assertEqual(watcher.get_structure_trend(up, 10), "UPTREND")
        self.assertEqual(watcher.get_structure_trend(down, 10), "DOWNTREND")

    def test_pattern_1_detects_body_breaks_without_using_wicks(self):
        bullish = [candle(1, 12, 30, 1, 10), candle(2, 10, 14, 9, 13)]
        bearish = [candle(1, 10, 30, 1, 12), candle(2, 12, 13, 8, 9)]

        self.assertEqual(watcher.check_pattern_1(bullish)[0], "P1_BULL")
        self.assertEqual(watcher.check_pattern_1(bearish)[0], "P1_BEAR")

    def test_pattern_1_allows_same_color_candles_and_only_alerts_on_break(self):
        candles = [
            candle(1, 12, 13, 9, 10),
            candle(2, 10, 11, 9, 11),
            candle(3, 11, 14, 10, 13),
        ]

        self.assertIsNone(watcher.check_pattern_1(candles[:2]))
        self.assertEqual(watcher.check_pattern_1(candles)[0], "P1_BULL")
        self.assertIsNone(
            watcher.check_pattern_1(candles + [candle(4, 12, 14, 11, 13)])
        )

    def test_pattern_2_detects_bullish_and_bearish_engulfing(self):
        cfg = {"min_pullback_candles": 1, "max_pullback_candles": 4}
        bullish = [candle(1, 12, 13, 11, 11.5), candle(2, 11.5, 14, 11.4, 13)]
        bearish = [candle(1, 11, 12, 10, 11.5), candle(2, 11.5, 11.6, 9, 10)]

        self.assertEqual(watcher.check_pattern_2(bullish, cfg)[0], "P2_BULL")
        self.assertEqual(watcher.check_pattern_2(bearish, cfg)[0], "P2_BEAR")

    def test_load_save_json_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "data.json")
            data = {"symbols": ["ETHUSDT"], "enabled": True}

            watcher.save_json(path, data)

            self.assertEqual(watcher.load_json(path, {}), data)
            self.assertEqual(watcher.load_json(os.path.join(directory, "missing.json"), []), [])

    def test_main_logs_alert_sends_push_and_persists_state(self):
        config = {
            "watchlist": ["ETHUSDT"],
            "timeframes": ["5m"],
            "enable_multi_tf": False,
            "structure_lookback": 10,
            "pattern1": {"enabled": True},
            "pattern2": {"enabled": False, "min_pullback_candles": 1, "max_pullback_candles": 4},
            "ntfy_topic": "test-topic",
        }
        candles = [
            candle(i, 10 + i * 0.1, 11 + i * 0.1, 9 + i * 0.1, 10.5 + i * 0.1)
            for i in range(20)
        ]
        candles[-2] = candle(19, 10.2, 12, 8.2, 9.8)
        candles[-1] = candle(20, 10.2, 13, 10.1, 12)

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "config.json")
            state_path = os.path.join(directory, "state.json")
            log_path = os.path.join(directory, "alerts.json")
            for path, data in ((config_path, config), (state_path, {}), (log_path, [])):
                with open(path, "w") as file:
                    json.dump(data, file)

            with (
                patch.object(watcher, "CONFIG_PATH", config_path),
                patch.object(watcher, "STATE_PATH", state_path),
                patch.object(watcher, "LOG_PATH", log_path),
                patch.object(watcher, "fetch_klines", return_value=candles),
                patch.object(watcher, "send_push") as send_push,
            ):
                watcher.main()

                with open(state_path) as file:
                    state = json.load(file)
                with open(log_path) as file:
                    logs = json.load(file)

                watcher.main()

            self.assertEqual(state["ETHUSDT_5m"], "20")
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0]["direction"], "BULL")
            send_push.assert_called_once()


if __name__ == "__main__":
    unittest.main()
