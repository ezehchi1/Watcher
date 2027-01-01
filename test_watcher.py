import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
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
    def setUp(self):
        self.process_pool_factory = patch.object(
            watcher,
            "ProcessPoolExecutor",
            side_effect=lambda max_workers: ThreadPoolExecutor(
                max_workers=max_workers
            ),
        )
        self.process_pool_mock = self.process_pool_factory.start()
        self.addCleanup(self.process_pool_factory.stop)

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
            result = watcher.fetch_klines("ETHUSD", limit=2)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["close"], 11.0)
        self.assertEqual(result[0]["close_time"], 1061)
        request = urlopen.call_args.args[0]
        self.assertIn("data-api.binance.vision", request.full_url)
        self.assertIn("symbol=ETHUSDT", request.full_url)

    def test_fetch_yahoo_klines_maps_pair_and_excludes_forming_candle(self):
        now = int(watcher.datetime.now(watcher.timezone.utc).timestamp())
        last_candle = now - now % 300
        payload = {
            "chart": {
                "result": [{
                    "timestamp": [last_candle - 600, last_candle - 300, last_candle],
                    "indicators": {
                        "quote": [{
                            "open": [1.0, 2.0, 3.0],
                            "high": [1.5, 2.5, 3.5],
                            "low": [0.5, 1.5, 2.5],
                            "close": [1.2, 2.2, 3.2],
                        }]
                    },
                }],
                "error": None,
            }
        }
        response = unittest.mock.Mock()
        response.read.return_value = json.dumps(payload).encode()
        response.__enter__ = lambda self: self
        response.__exit__ = lambda *args: None

        with patch("watcher.urllib.request.urlopen", return_value=response) as urlopen:
            result = watcher.fetch_klines("AUDJPY", limit=2)

        self.assertEqual(len(result), 2)
        self.assertEqual(result[-1]["close"], 2.2)
        self.assertEqual(result[-1]["open_time"], (last_candle - 300) * 1000)
        request = urlopen.call_args.args[0]
        self.assertIn("query1.finance.yahoo.com", request.full_url)
        self.assertIn("AUDJPY=X", request.full_url)
        self.assertIn("interval=5m", request.full_url)

    def test_binance_fetch_uses_requested_timeframe(self):
        raw = [
            [1000, "10", "12", "9", "11", "100", 1060],
            [2000, "11", "13", "10", "12", "100", 2060],
        ]
        response = unittest.mock.Mock()
        response.read.return_value = json.dumps(raw).encode()
        response.__enter__ = lambda self: self
        response.__exit__ = lambda *args: None

        for timeframe in ("15m", "1h"):
            with self.subTest(timeframe=timeframe), patch(
                "watcher.urllib.request.urlopen",
                return_value=response,
            ) as urlopen:
                watcher.fetch_klines("ETHUSD", interval=timeframe, limit=2)
                self.assertIn(f"interval={timeframe}", urlopen.call_args.args[0].full_url)

    def test_yahoo_hourly_candle_close_time_uses_one_hour(self):
        now = int(watcher.datetime.now(watcher.timezone.utc).timestamp())
        last_candle = now - now % 3600
        payload = {
            "chart": {
                "result": [{
                    "timestamp": [last_candle - 7200, last_candle - 3600, last_candle],
                    "indicators": {
                        "quote": [{
                            "open": [1.0, 2.0, 3.0],
                            "high": [1.5, 2.5, 3.5],
                            "low": [0.5, 1.5, 2.5],
                            "close": [1.2, 2.2, 3.2],
                        }]
                    },
                }],
                "error": None,
            }
        }
        response = unittest.mock.Mock()
        response.read.return_value = json.dumps(payload).encode()
        response.__enter__ = lambda self: self
        response.__exit__ = lambda *args: None

        with patch("watcher.urllib.request.urlopen", return_value=response) as urlopen:
            result = watcher.fetch_klines("AUDJPY", interval="1h", limit=2)

        self.assertEqual(result[-1]["open_time"], (last_candle - 3600) * 1000)
        self.assertEqual(result[-1]["close_time"], last_candle * 1000)
        self.assertIn("interval=1h", urlopen.call_args.args[0].full_url)

    def test_supported_timeframes_are_available(self):
        self.assertEqual(
            watcher.SUPPORTED_TIMEFRAMES,
            {"5m": 300, "15m": 900, "1h": 3600},
        )
        with self.assertRaisesRegex(ValueError, "Unsupported timeframe"):
            watcher.fetch_klines("ETHUSD", interval="4h")

    def test_run_forever_waits_for_next_five_minute_boundary(self):
        with (
            patch.object(watcher, "main") as main,
            patch.object(watcher.time, "time", return_value=305),
            patch.object(watcher.time, "sleep", side_effect=KeyboardInterrupt) as sleep,
        ):
            with self.assertRaises(KeyboardInterrupt):
                watcher.run_forever()

        main.assert_called_once_with()
        sleep.assert_called_once_with(295)

    def test_config_uses_only_supported_symbols_and_includes_image_pairs(self):
        config = watcher.load_json(watcher.CONFIG_PATH, {})
        expected_image_symbols = {
            "AUDJPY", "ETHUSD", "CADJPY", "USDCAD", "AUDCAD", "EURAUD",
            "XAGUSD", "GBPAUD", "USDCHF", "EURCAD", "EURJPY", "XAUUSD",
            "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "US100", "AUDUSD", "GBPJPY",
        }

        self.assertEqual(config["timeframes"], ["5m", "15m", "1h"])
        self.assertEqual(len(config["watchlist"]), len(set(config["watchlist"])))
        expected_symbols = {
            "AUDJPY", "ETHUSD", "CADJPY", "USDCAD", "AUDCAD", "EURAUD",
            "XAGUSD", "GBPAUD", "USDCHF", "EURCAD", "EURJPY", "XAUUSD",
            "BTCUSD", "EURUSD", "GBPUSD", "USDJPY", "US100", "AUDUSD",
            "GBPJPY", "XRPUSD", "TONUSD", "SUIUSD",
        }
        self.assertEqual(set(config["watchlist"]), expected_symbols)
        self.assertTrue(expected_image_symbols.issubset(config["watchlist"]))
        self.assertEqual(
            set(config["watchlist"]) & set(watcher.BINANCE_SYMBOLS),
            {"ETHUSD", "XRPUSD", "TONUSD", "BTCUSD", "SUIUSD"},
        )
        self.assertTrue(
            set(config["watchlist"]).issubset(
                set(watcher.BINANCE_SYMBOLS) | set(watcher.YAHOO_SYMBOLS)
            )
        )
        self.assertEqual(watcher.YAHOO_SYMBOLS["XAGUSD"], "SI=F")
        self.assertEqual(watcher.YAHOO_SYMBOLS["XAUUSD"], "GC=F")

    def test_main_discards_pending_alerts_for_removed_pairs(self):
        config = {
            "watchlist": ["ETHUSD"],
            "timeframes": ["5m", "15m", "1h"],
            "pattern1": {"enabled": False},
            "pattern2": {"enabled": False},
            "ntfy_topic": "test-topic",
        }
        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "config.json")
            state_path = os.path.join(directory, "state.json")
            log_path = os.path.join(directory, "alerts.json")
            for path, data in (
                (config_path, config),
                (
                    state_path,
                    {
                        "_pending_alerts": [
                            {
                                "id": "DOGEUSD_5m_123",
                                "symbol": "DOGEUSD",
                                "timeframe": "5m",
                                "direction": "BULL",
                                "setup_completed": "test",
                                "high_sent": False,
                                "low_sent": False,
                            }
                        ]
                    },
                ),
                (log_path, []),
            ):
                with open(path, "w") as file:
                    json.dump(data, file)

            with (
                patch.object(watcher, "CONFIG_PATH", config_path),
                patch.object(watcher, "STATE_PATH", state_path),
                patch.object(watcher, "LOG_PATH", log_path),
                patch.object(
                    watcher,
                    "fetch_klines",
                    return_value=[candle(100, 10, 10, 10, 10)],
                ),
            ):
                watcher.main()

            with open(state_path) as file:
                state = json.load(file)

        self.assertNotIn("_pending_alerts", state)

    def test_pattern_1_triggers_on_final_bull_confirmation_without_boundary_cross(self):
        setup = [
            candle(0, 8, 13, 7, 12),
            candle(1, 9, 10, 8, 10),
            candle(2, 10, 10.5, 8, 9),
            candle(3, 9, 9.5, 7, 8),
            candle(4, 8, 11, 7.5, 10.5),
        ]
        self.assertEqual(watcher.check_pattern_1(setup)[0], "P1_BULL")

        before_cross = setup[:-1] + [candle(4, 8, 10, 7.5, 9.9)]
        self.assertEqual(watcher.check_pattern_1(before_cross)[0], "P1_BULL")

    def test_pattern_1_triggers_on_final_bear_confirmation_without_boundary_cross(self):
        setup = [
            candle(0, 12, 13, 7, 8),
            candle(1, 11, 12, 10, 10),
            candle(2, 10, 12, 9.5, 11),
            candle(3, 11, 13, 10.5, 12),
            candle(4, 12, 12.5, 8.5, 9.5),
        ]
        self.assertEqual(watcher.check_pattern_1(setup)[0], "P1_BEAR")

        before_cross = setup[:-1] + [candle(4, 12, 12.5, 10.1, 10.5)]
        self.assertEqual(watcher.check_pattern_1(before_cross)[0], "P1_BEAR")

    def test_pattern_1_rejects_setup_that_left_the_zone_before_confirmation(self):
        candles = [
            candle(1, 9, 10, 8, 10),
            candle(2, 12, 12.5, 10.5, 11),
            candle(3, 11, 11.5, 10, 10.5),
            candle(4, 10.5, 12, 10, 11.5),
        ]
        self.assertIsNone(watcher.check_pattern_1(candles))

    def test_pattern_2_detects_bullish_and_bearish_engulfing(self):
        cfg = {"min_pullback_candles": 1}
        bullish = [candle(1, 12, 13, 11, 11.5), candle(2, 11.5, 14, 11.4, 13)]
        bearish = [candle(1, 11, 12, 10, 11.5), candle(2, 11.5, 11.6, 9, 10)]

        self.assertEqual(watcher.check_pattern_2(bullish, cfg)[0], "P2_BULL")
        self.assertEqual(watcher.check_pattern_2(bearish, cfg)[0], "P2_BEAR")

    def test_pattern_2_accepts_pullbacks_longer_than_four_candles(self):
        cfg = {"min_pullback_candles": 1}
        bearish_pullback = [
            candle(i, 10 + i, 11 + i, 8 + i, 9 + i)
            for i in range(9)
        ]
        bullish_confirmation = candle(10, 17, 20, 16, 19)
        self.assertEqual(
            watcher.check_pattern_2(bearish_pullback + [bullish_confirmation], cfg)[0],
            "P2_BULL",
        )

        bullish_pullback = [
            candle(i, 10 + i, 12 + i, 9 + i, 11 + i)
            for i in range(9)
        ]
        bearish_confirmation = candle(10, 12, 13, 8, 9)
        self.assertEqual(
            watcher.check_pattern_2(bullish_pullback + [bearish_confirmation], cfg)[0],
            "P2_BEAR",
        )

    def test_load_save_json_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "data.json")
            data = {"symbols": ["ETHUSDT"], "enabled": True}

            watcher.save_json(path, data)

            self.assertEqual(watcher.load_json(path, {}), data)
            self.assertEqual(watcher.load_json(os.path.join(directory, "missing.json"), []), [])

    def test_main_logs_alert_sends_push_and_persists_state(self):
        config = {
            "watchlist": ["ETHUSD"],
            "pattern1": {"enabled": True},
            "pattern2": {"enabled": True, "min_pullback_candles": 1},
            "ntfy_topic": "test-topic",
        }
        candles = [
            candle(i, 10 + i * 0.1, 11 + i * 0.1, 9 + i * 0.1, 10.5 + i * 0.1)
            for i in range(20)
        ]
        candles[-3] = candle(18, 9, 13, 8, 12.2)
        candles[-2] = candle(19, 12.2, 12.5, 10, 11)
        candles[-1] = candle(20, 11, 13, 10.5, 12.5)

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
                patch.object(watcher.time, "time", return_value=65),
            ):
                watcher.main()

                with open(state_path) as file:
                    state = json.load(file)
                with open(log_path) as file:
                    logs = json.load(file)

                watcher.main()

            self.assertEqual(state["ETHUSD_5m"], "20")
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0], {"symbol": "ETHUSD"})
            self.assertEqual(send_push.call_count, 2)
            self.assertEqual(
                send_push.call_args_list[0].kwargs,
                {
                    "topic": "test-topic",
                    "title": "Got it",
                    "message": "Got it",
                    "priority": "high",
                },
            )
            self.assertEqual(
                send_push.call_args_list[1].kwargs,
                {
                    "topic": "test-topic",
                    "title": "ETHUSD BULL (5m)",
                    "message": "ETHUSD BULL (5m)\nSetup completed: 1970-01-01 01:01:00 WAT",
                    "priority": "low",
                },
            )

    def test_main_fetches_pairs_concurrently(self):
        config = {
            "watchlist": ["ETHUSD", "XRPUSD"],
            "pattern1": {"enabled": False},
            "pattern2": {"enabled": False},
            "ntfy_topic": "test-topic",
        }
        barrier = threading.Barrier(2)

        def fetch(_symbol, interval, limit):
            self.assertEqual(interval, "5m")
            self.assertEqual(limit, watcher.CATCHUP_CANDLE_LIMIT)
            barrier.wait(timeout=2)
            return [candle(100, 10, 10, 10, 10)]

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
                patch.object(watcher, "fetch_klines", side_effect=fetch),
            ):
                watcher.main()

            with open(state_path) as file:
                state = json.load(file)

        self.assertEqual(state, {"ETHUSD_5m": "100", "XRPUSD_5m": "100"})

    def test_main_skips_stale_catchup_signals_and_only_checks_latest_candle(self):
        config = {
            "watchlist": ["ETHUSD"],
            "pattern1": {"enabled": True},
            "pattern2": {
                "enabled": False,
                "min_pullback_candles": 1,
            },
            "ntfy_topic": "test-topic",
        }
        candles = [
            candle(1000, 9, 13, 8, 12),
            candle(2000, 12, 14, 9, 11),
            candle(3000, 11, 14, 10, 13),
            candle(4000, 13, 14, 8, 9),
        ]

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "config.json")
            state_path = os.path.join(directory, "state.json")
            log_path = os.path.join(directory, "alerts.json")
            for path, data in (
                (config_path, config),
                (
                    state_path,
                    {
                        "ETHUSD_5m": "1000",
                        "_pending_alerts": [
                            {
                                "id": "ETHUSD_1000",
                                "symbol": "ETHUSD",
                                "direction": "BULL",
                                "setup_completed": "1970-01-01 01:01:00 WAT",
                                "high_sent": True,
                                "low_sent": False,
                            }
                        ],
                    },
                ),
                (log_path, []),
            ):
                with open(path, "w") as file:
                    json.dump(data, file)

            with (
                patch.object(watcher, "CONFIG_PATH", config_path),
                patch.object(watcher, "STATE_PATH", state_path),
                patch.object(watcher, "LOG_PATH", log_path),
                patch.object(watcher, "fetch_klines", return_value=candles),
                patch.object(watcher, "send_push") as send_push,
                patch.object(watcher.time, "time", return_value=65),
            ):
                watcher.main()

            with open(state_path) as file:
                state = json.load(file)
            with open(log_path) as file:
                logs = json.load(file)

        self.assertEqual(state["ETHUSD_5m"], "4000")
        self.assertNotIn("_pending_alerts", state)
        self.assertEqual(len(logs), 1)
        self.assertEqual(
            {
                call.kwargs["title"]
                for call in send_push.call_args_list
                if call.kwargs["priority"] == "low"
            },
            {"ETHUSD BEAR (5m)"},
        )
        self.assertEqual(send_push.call_count, 2)

    def test_process_pair_drops_signal_when_latest_candle_is_stale(self):
        config = {
            "pattern1": {"enabled": True},
            "pattern2": {"enabled": False},
        }
        candles = [
            candle(1000, 9, 13, 8, 12),
            candle(2000, 12, 14, 9, 13),
        ]

        with (
            patch.object(watcher, "fetch_klines", return_value=candles),
            patch.object(watcher, "send_push") as send_push,
            patch.object(watcher.time, "time", return_value=600),
        ):
            result = watcher.process_pair(
                "ETHUSD",
                "5m",
                config,
                "1000",
                [],
                "test-topic",
            )

        send_push.assert_not_called()
        self.assertEqual(result["cursor"], "2000")
        self.assertEqual(result["new_alerts"], [])

    def test_process_pair_includes_timeframe_when_fetch_fails(self):
        with patch.object(
            watcher,
            "fetch_klines",
            side_effect=RuntimeError("provider unavailable"),
        ):
            result = watcher.process_pair(
                "ETHUSD",
                "15m",
                {},
                None,
                [],
                "test-topic",
            )

        self.assertEqual(result["symbol"], "ETHUSD")
        self.assertEqual(result["timeframe"], "15m")
        self.assertIn("provider unavailable", result["error"])

    def test_process_pair_includes_timeframe_when_no_candles_return(self):
        with patch.object(watcher, "fetch_klines", return_value=[]):
            result = watcher.process_pair(
                "ETHUSD",
                "1h",
                {},
                None,
                [],
                "test-topic",
            )

        self.assertEqual(result["timeframe"], "1h")
        self.assertEqual(result["error"], "Error fetching ETHUSD_1h: no closed candles returned")

    def test_process_symbol_scans_each_timeframe_with_its_own_cursor(self):
        cursors = {"5m": "500", "15m": "1500", "1h": "3600"}
        pending = {"5m": [], "15m": [], "1h": []}
        with patch.object(
            watcher,
            "process_pair",
            side_effect=lambda symbol, timeframe, *_args: {"timeframe": timeframe},
        ) as process_pair:
            results = watcher.process_symbol(
                "ETHUSD",
                ["5m", "15m", "1h"],
                {},
                cursors,
                pending,
                "test-topic",
            )

        self.assertEqual([result["timeframe"] for result in results], ["5m", "15m", "1h"])
        self.assertEqual(
            [call.args[3] for call in process_pair.call_args_list],
            ["500", "1500", "3600"],
        )

    def test_main_sends_pair_notifications_independently(self):
        config = {
            "watchlist": ["ETHUSD", "XRPUSD"],
            "pattern1": {"enabled": True},
            "pattern2": {
                "enabled": False,
                "min_pullback_candles": 1,
            },
            "ntfy_topic": "test-topic",
        }
        candles = [
            candle(i, 10 + i * 0.1, 11 + i * 0.1, 9 + i * 0.1, 10.5 + i * 0.1)
            for i in range(20)
        ]
        candles[-3] = candle(18, 9, 13, 8, 12.2)
        candles[-2] = candle(19, 12.2, 12.5, 10, 11)
        candles[-1] = candle(20, 11, 13, 10.5, 12.5)
        notification_barrier = threading.Barrier(2)

        def send_push(**kwargs):
            notification_barrier.wait(timeout=2)
            if kwargs["title"] == "ETHUSD BULL (5m)":
                raise RuntimeError("temporary ntfy failure")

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
                patch.object(watcher, "send_push", side_effect=send_push) as push,
                patch.object(watcher.time, "time", return_value=65),
            ):
                watcher.main()

            self.assertEqual(push.call_count, 4)
            with open(state_path) as file:
                state = json.load(file)
            self.assertEqual(
                [
                    (alert["symbol"], alert["timeframe"])
                    for alert in state["_pending_alerts"]
                ],
                [("ETHUSD", "5m")],
            )
            self.assertTrue(state["_pending_alerts"][0]["high_sent"])
            self.assertFalse(state["_pending_alerts"][0]["low_sent"])
            self.assertEqual(self.process_pool_mock.call_count, 2)
            self.assertEqual(
                [
                    call.kwargs["max_workers"]
                    for call in self.process_pool_mock.call_args_list
                ],
                [1, 1],
            )

    def test_pending_alert_resumes_after_partial_delivery(self):
        alert = {
            "id": "ETHUSD_2000",
            "symbol": "ETHUSD",
            "timeframe": "15m",
            "direction": "BULL",
            "setup_completed": "1970-01-01 01:01:00 WAT",
            "high_sent": False,
            "low_sent": False,
        }

        with patch.object(
            watcher,
            "send_push",
            side_effect=[None, RuntimeError("temporary ntfy failure")],
        ) as send_push:
            self.assertFalse(watcher.send_signal_notifications("test-topic", alert))

        self.assertTrue(alert["high_sent"])
        self.assertFalse(alert["low_sent"])
        self.assertEqual(send_push.call_count, 2)

        with patch.object(watcher, "send_push") as send_push:
            self.assertTrue(watcher.send_signal_notifications("test-topic", alert))

        send_push.assert_called_once_with(
            topic="test-topic",
            title="ETHUSD BULL (15m)",
            message="ETHUSD BULL (15m)\nSetup completed: 1970-01-01 01:01:00 WAT",
            priority="low",
        )

    def test_main_persists_and_retries_rate_limited_alert(self):
        config = {
            "watchlist": ["ETHUSD"],
            "pattern1": {"enabled": True},
            "pattern2": {
                "enabled": False,
                "min_pullback_candles": 1,
            },
            "ntfy_topic": "test-topic",
        }
        candles = [
            candle(1000, 9, 13, 8, 12),
            candle(2000, 12, 14, 9, 11),
            candle(3000, 11, 14, 10, 13),
        ]

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "config.json")
            state_path = os.path.join(directory, "state.json")
            log_path = os.path.join(directory, "alerts.json")
            for path, data in (
                (config_path, config),
                (state_path, {"ETHUSD_5m": "1000"}),
                (log_path, []),
            ):
                with open(path, "w") as file:
                    json.dump(data, file)

            with (
                patch.object(watcher, "CONFIG_PATH", config_path),
                patch.object(watcher, "STATE_PATH", state_path),
                patch.object(watcher, "LOG_PATH", log_path),
                patch.object(watcher, "fetch_klines", return_value=candles),
                patch.object(
                    watcher,
                    "send_push",
                    side_effect=[None, RuntimeError("HTTP 429")],
                ),
                patch.object(watcher.time, "time", return_value=65),
            ):
                watcher.main()

            with open(state_path) as file:
                state = json.load(file)
            self.assertEqual(len(state["_pending_alerts"]), 1)
            self.assertTrue(state["_pending_alerts"][0]["high_sent"])
            self.assertFalse(state["_pending_alerts"][0]["low_sent"])

            with (
                patch.object(watcher, "CONFIG_PATH", config_path),
                patch.object(watcher, "STATE_PATH", state_path),
                patch.object(watcher, "LOG_PATH", log_path),
                patch.object(watcher, "fetch_klines", return_value=candles),
                patch.object(watcher, "send_push") as send_push,
                patch.object(watcher.time, "time", return_value=65),
            ):
                watcher.main()

            send_push.assert_called_once_with(
                topic="test-topic",
                title="ETHUSD BULL (5m)",
                message="ETHUSD BULL (5m)\nSetup completed: 1970-01-01 01:01:03 WAT",
                priority="low",
            )
            with open(state_path) as file:
                state = json.load(file)
            self.assertNotIn("_pending_alerts", state)


if __name__ == "__main__":
    unittest.main()
