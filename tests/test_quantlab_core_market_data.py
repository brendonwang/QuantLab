import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from urllib.request import HTTPRedirectHandler

from quantlab_core import (
    AlpacaMarketDataProvider,
    CorporateActionEvent,
    CsvDailyMarketDataProvider,
    DailyOHLCV,
    FixtureMarketDataProvider,
    Instrument,
    TiingoMarketDataProvider,
    TransactionCostModel,
    Universe,
    run_historical_backtest,
)


class MarketDataTests(unittest.TestCase):
    def setUp(self):
        self.bars = [
            DailyOHLCV("spy", date(2024, 1, 3), 101, 103, 100, 102, 12),
            DailyOHLCV("SPY", date(2024, 1, 2), 99, 102, 98, 101, 10),
            DailyOHLCV("QQQ", date(2024, 1, 2), 50, 51, 49, 50, 8),
        ]

    def test_schemas_normalize_and_reject_bad_market_values(self):
        self.assertEqual(Instrument("spy", "S&P 500").symbol, "SPY")
        self.assertEqual(Universe("core", (Instrument("spy", "S&P 500"),)).name, "core")
        for kwargs in (
            {"open": 0},
            {"open": None},
            {"open": float("nan")},
            {"open": float("inf")},
            {"high": 99},
            {"low": 104},
            {"close": float("nan")},
            {"volume": -1},
            {"adjusted_open": 100},
            {
                "adjusted_close": float("nan"),
                "adjusted_open": 99,
                "adjusted_high": 102,
                "adjusted_low": 98,
            },
            {"adjusted_open": 99, "adjusted_high": 98, "adjusted_low": 97, "adjusted_close": 99},
            {"dividend_cash": -1},
            {"split_factor": 0},
            {"open": True},
            {"high": "102"},
            {"volume": True},
            {"adjusted_volume": False},
            {"dividend_cash": True},
            {"split_factor": True},
            {"data_origin": "provider-label-is-not-origin"},
            {"corporate_actions_status": "incomplete"},
            {"close": 10**1000},
            {"retrieved_at": datetime(2024, 1, 2, 19)},
            {"retrieved_at": "2024-01-02T19:00:00Z"},
        ):
            values = dict(
                symbol="SPY",
                session=date(2024, 1, 2),
                open=100,
                high=102,
                low=99,
                close=101,
                volume=5,
            )
            values.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                DailyOHLCV(**values)

        normalized = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            100,
            102,
            99,
            101,
            5,
            retrieved_at=datetime(2024, 1, 2, 19, tzinfo=timezone(timedelta(hours=-5))),
        )
        self.assertEqual(normalized.retrieved_at, datetime(2024, 1, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(
            normalized,
            replace(normalized, retrieved_at=datetime(2024, 1, 3, 1, tzinfo=timezone.utc)),
        )

    def test_known_data_origins_require_nonblank_provider_and_license(self):
        for origin in ("provider_api", "operator_csv", "synthetic_generated"):
            for field in ("provider", "license"):
                for invalid in (" ", None):
                    labels = {"provider": "Tiingo", "license": "internal use"}
                    labels[field] = invalid
                    with self.subTest(origin=origin, field=field, invalid=invalid):
                        with self.assertRaises(ValueError):
                            DailyOHLCV(
                                "SPY", date(2024, 1, 2), 100, 102, 99, 101, 5,
                                data_origin=origin, **labels,
                            )
        self.assertEqual(
            DailyOHLCV("SPY", date(2024, 1, 2), 100, 102, 99, 101, 5).data_origin,
            "unspecified",
        )

    def test_corporate_action_event_validates_and_normalizes_provenance(self):
        event = CorporateActionEvent(
            "00000000-0000-0000-0000-00000000000A",
            "cash_dividends",
            date(2024, 1, 2),
            date(2024, 1, 3),
            "a" * 64,
        )
        self.assertEqual(event.event_id, "00000000-0000-0000-0000-00000000000a")
        for args in (
            ("bad", "cash_dividends", date(2024, 1, 2), date(2024, 1, 3), "a" * 64),
            (event.event_id, "stock_dividends", date(2024, 1, 2), date(2024, 1, 3), "a" * 64),
            (event.event_id, "cash_dividends", datetime(2024, 1, 2), date(2024, 1, 3), "a" * 64),
            (event.event_id, "cash_dividends", date(2024, 1, 2), date(2024, 1, 3), "g" * 64),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                CorporateActionEvent(*args)

    def test_rights_review_must_be_a_small_canonical_json_object(self):
        review = '{"provider":"Tiingo","reviewed_on":"2026-10-17"}'
        bar = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            100,
            102,
            99,
            101,
            5,
            rights_review_json=review,
        )
        self.assertEqual(bar.rights_review_json, review)

        for invalid in (
            1,
            "[]",
            '{"reviewed_on":"2026-10-17", "provider":"Tiingo"}',
            '{"provider":NaN}',
            '{"provider":"' + ("x" * 16_384) + '"}',
        ):
            with self.subTest(invalid_type=type(invalid).__name__), self.assertRaises(ValueError):
                DailyOHLCV(
                    "SPY",
                    date(2024, 1, 2),
                    100,
                    102,
                    99,
                    101,
                    5,
                    rights_review_json=invalid,
                )

    def test_fixture_is_stable_and_filters_inclusive_range(self):
        provider = FixtureMarketDataProvider(self.bars)
        result = provider.get_daily("spy", date(2024, 1, 2), date(2024, 1, 3))
        self.assertEqual([bar.session for bar in result], [date(2024, 1, 2), date(2024, 1, 3)])
        self.assertEqual(
            [bar.corporate_actions_status for bar in result], ["unknown", "unknown"]
        )
        self.assertEqual(result, provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 3)))

    def test_csv_status_round_trip_and_missing_status_defaults_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bars.csv"
            path.write_text(
                "session,symbol,open,high,low,close,volume,corporate_actions_status\n"
                "2024-01-02,SPY,100,102,99,101,50,verified\n"
                "2024-01-03,SPY,101,103,100,102,60,snapshot\n",
                encoding="utf-8",
            )
            provider = CsvDailyMarketDataProvider(
                path, provider="Fixture", license="local only"
            )
            bars = provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 3))
            self.assertEqual(
                [bar.corporate_actions_status for bar in bars], ["verified", "snapshot"]
            )
            path.write_text(
                "session,symbol,open,high,low,close,volume\n"
                "2024-01-02,SPY,100,102,99,101,50\n",
                encoding="utf-8",
            )
            self.assertEqual(
                provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))[0]
                .corporate_actions_status,
                "unknown",
            )

    def test_rejects_duplicate_fixture_and_invalid_range(self):
        with self.assertRaises(ValueError):
            FixtureMarketDataProvider([self.bars[0], self.bars[0]])
        with self.assertRaises(ValueError):
            FixtureMarketDataProvider(self.bars).get_daily(
                "SPY", date(2024, 1, 3), date(2024, 1, 2)
            )

    def test_rejects_datetime_where_calendar_dates_are_required(self):
        with self.assertRaises(ValueError):
            DailyOHLCV("SPY", datetime(2024, 1, 2), 100, 102, 99, 101, 5)
        with self.assertRaises(ValueError):
            FixtureMarketDataProvider(self.bars).get_daily(
                "SPY", datetime(2024, 1, 2), date(2024, 1, 3)
            )

    def test_tiingo_sends_token_in_header_and_preserves_raw_daily_fields(self):
        events = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                events.append("payload")
                return json.dumps(
                    [
                        {
                            "date": "2024-01-03T00:00:00Z",
                            "open": 101,
                            "high": 103,
                            "low": 100,
                            "close": 102,
                            "volume": 12,
                            "adjOpen": 1,
                            "adjHigh": 1,
                            "adjLow": 1,
                            "adjClose": 1,
                            "adjVolume": 999,
                            "divCash": 0.5,
                            "splitFactor": 2,
                        }
                    ]
                ).encode()

        receipt = datetime(2024, 1, 4, 15, 6, 7, tzinfo=timezone.utc)
        with (
            patch("quantlab_core.market_data.urlopen", return_value=Response()) as fetch,
            patch(
                "quantlab_core.market_data._utc_now",
                side_effect=lambda: (events.append("receipt"), receipt)[1],
            ),
        ):
            result = TiingoMarketDataProvider("secret-token").get_daily(
                "spy", date(2024, 1, 2), date(2024, 1, 3)
            )
        self.assertEqual(events, ["payload", "receipt"])
        self.assertEqual(result[0].retrieved_at, receipt)
        self.assertEqual(result[0].retrieved_at.tzinfo, timezone.utc)
        request = fetch.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Token secret-token")
        self.assertNotIn("secret-token", request.full_url)
        self.assertEqual(
            parse_qs(urlparse(request.full_url).query),
            {"startDate": ["2024-01-02"], "endDate": ["2024-01-03"]},
        )
        self.assertEqual((result[0].open, result[0].close, result[0].volume), (101, 102, 12))
        self.assertEqual(
            (result[0].adjusted_open, result[0].adjusted_close, result[0].adjusted_volume),
            (1, 1, 999),
        )
        self.assertEqual((result[0].dividend_cash, result[0].split_factor), (0.5, 2))
        self.assertEqual(result[0].data_origin, "provider_api")
        # Presence of action values in a provider row is not evidence that the
        # requested interval is complete or that delayed corrections are final.
        self.assertEqual(result[0].corporate_actions_status, "snapshot")
        self.assertEqual(
            (result[0].provider, result[0].license),
            ("Tiingo", "Tiingo EOD API; rights depend on plan and remain unverified"),
        )

    def test_tiingo_rejects_bad_records_and_sanitizes_request_errors(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return b'[{"date":"2024-01-03","open":0}]'

        provider = TiingoMarketDataProvider("secret-token")
        with patch("quantlab_core.market_data.urlopen", return_value=Response()):
            with self.assertRaisesRegex(ValueError, "invalid Tiingo daily record"):
                provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 3))
        with patch("quantlab_core.market_data.urlopen", side_effect=RuntimeError("secret-token")):
            with self.assertRaisesRegex(RuntimeError, "request failed") as error:
                provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 3))
        self.assertNotIn("secret-token", str(error.exception))

    def test_alpaca_rejects_future_and_recent_sip_daily_ranges(self):
        end = date(2026, 11, 17)
        with self.assertRaisesRegex(ValueError, "end must be in the past"):
            AlpacaMarketDataProvider.validate_request_window(
                date(2026, 11, 18), "iex",
                now=datetime(2026, 11, 18, 0, 15, tzinfo=timezone.utc),
            )
        with self.assertRaisesRegex(ValueError, "at least 15 minutes old"):
            AlpacaMarketDataProvider.validate_request_window(
                end, "sip",
                now=datetime(2026, 11, 18, 0, 14, 58, tzinfo=timezone.utc),
            )
        self.assertIsNone(
            AlpacaMarketDataProvider.validate_request_window(
                end, "sip",
                now=datetime(2026, 11, 18, 0, 15, tzinfo=timezone.utc),
            )
        )
        self.assertIsNone(
            AlpacaMarketDataProvider.validate_request_window(
                end, "iex",
                now=datetime(2026, 11, 18, 0, 0, 1, tzinfo=timezone.utc),
            )
        )
        self.assertIsNone(
            AlpacaMarketDataProvider.validate_request_window(
                end, "otc",
                now=datetime(2026, 11, 18, 0, 0, 1, tzinfo=timezone.utc),
            )
        )
        with self.assertRaisesRegex(ValueError, "unsupported Alpaca"):
            AlpacaMarketDataProvider("key", "secret", feed="overnight")

    def test_alpaca_uses_trading_headers_explicit_feed_and_validates_pagination(self):
        events = []

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                events.append("payload")
                return json.dumps(self.payload).encode()

        pages = [
            {
                "symbol": "SPY",
                "currency": "USD",
                "bars": [
                    {
                        "t": "2024-01-03T05:00:00Z", "o": 101, "h": 103,
                        "l": 100, "c": 102, "v": 12, "n": 1, "vw": 102,
                    }
                ],
                "next_page_token": "page-2",
            },
            {
                "symbol": "SPY",
                "bars": [
                    {
                        "t": "2024-01-02T05:00:00Z", "o": 99, "h": 102,
                        "l": 98, "c": 101, "v": 10, "n": 1, "vw": 101,
                    }
                ],
                "next_page_token": None,
            },
            {
                "symbol": "SPY",
                "bars": [
                    {
                        "t": "2024-01-02T05:00:00Z", "o": 98, "h": 101,
                        "l": 97, "c": 100, "v": 11, "n": 1, "vw": 100,
                    }
                ],
                "next_page_token": "adjusted-page-2",
            },
            {
                "symbol": "SPY",
                "bars": [
                    {
                        "t": "2024-01-03T05:00:00Z", "o": 100, "h": 102,
                        "l": 99, "c": 101, "v": 12, "n": 1, "vw": 101,
                    }
                ],
                "next_page_token": None,
            },
            {"corporate_actions": {}, "next_page_token": None},
        ]
        receipt = datetime(2024, 1, 4, 15, 6, 7, tzinfo=timezone.utc)
        with (
            patch(
                "quantlab_core.market_data.urlopen",
                side_effect=[Response(page) for page in pages],
            ) as fetch,
            patch(
                "quantlab_core.market_data._utc_now",
                side_effect=lambda: (events.append("receipt"), receipt)[1],
            ),
        ):
            result = AlpacaMarketDataProvider("key", "secret", feed="otc").get_daily(
                "spy", date(2024, 1, 2), date(2024, 1, 3)
            )
        self.assertEqual([bar.session for bar in result], [date(2024, 1, 2), date(2024, 1, 3)])
        self.assertEqual(
            (result[0].provider, result[0].license),
            (
                "Alpaca",
                "Alpaca historical bars feed=otc; adjustment=all; rights unverified",
            ),
        )
        self.assertEqual(
            (result[0].open, result[0].adjusted_open, result[0].adjusted_volume),
            (99, 98, 11),
        )
        self.assertEqual((result[1].open, result[1].adjusted_open), (101, 100))
        self.assertEqual(events, ["payload"] * 5 + ["receipt"])
        self.assertEqual({bar.retrieved_at for bar in result}, {receipt})
        self.assertEqual(result[0].retrieved_at.tzinfo, timezone.utc)
        first, second = (call.args[0] for call in fetch.call_args_list[:2])
        self.assertEqual(first.get_header("Apca-api-key-id"), "key")
        self.assertEqual(first.get_header("Apca-api-secret-key"), "secret")
        self.assertNotIn("secret", first.full_url)
        first_query = parse_qs(urlparse(first.full_url).query)
        second_query = parse_qs(urlparse(second.full_url).query)
        self.assertEqual(first_query["feed"], ["otc"])
        self.assertEqual(first_query["currency"], ["USD"])
        self.assertEqual(first_query["adjustment"], ["raw"])
        self.assertEqual(second_query["page_token"], ["page-2"])
        adjusted_first, adjusted_second = (
            call.args[0] for call in fetch.call_args_list[2:4]
        )
        self.assertEqual(parse_qs(urlparse(adjusted_first.full_url).query)["adjustment"], ["all"])
        adjusted_first_query = parse_qs(urlparse(adjusted_first.full_url).query)
        adjusted_second_query = parse_qs(urlparse(adjusted_second.full_url).query)
        self.assertEqual(adjusted_first_query["feed"], ["otc"])
        self.assertEqual(adjusted_first_query["currency"], ["USD"])
        self.assertEqual(adjusted_first_query["start"], ["2024-01-02T00:00:00Z"])
        self.assertEqual(adjusted_first_query["end"], ["2024-01-03T23:59:59Z"])
        self.assertEqual(adjusted_first_query["adjustment"], ["all"])
        self.assertEqual(adjusted_second_query["adjustment"], ["all"])
        self.assertEqual(adjusted_second_query["page_token"], ["adjusted-page-2"])

    def test_alpaca_rejects_raw_adjusted_session_mismatch(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response({
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-02T05:00:00Z", "o": 100, "h": 102,
                              "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101}],
                    "next_page_token": None,
                }),
                Response({
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-03T05:00:00Z", "o": 100, "h": 102,
                              "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101}],
                    "next_page_token": None,
                }),
            ],
        ) as fetch, self.assertRaisesRegex(ValueError, "different sessions"):
            AlpacaMarketDataProvider("key", "secret").get_daily(
                "SPY", date(2024, 1, 2), date(2024, 1, 3)
            )
        self.assertEqual(fetch.call_count, 2)

    def test_alpaca_uses_new_york_midnight_for_standard_and_daylight_sessions(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        provider = AlpacaMarketDataProvider("key", "secret")
        for session, timestamp in (
            (date(2024, 1, 3), "2024-01-02T23:00:00-06:00"),
            (date(2024, 7, 3), "2024-07-02T21:00:00-07:00"),
            (date(2024, 1, 3), "2024-01-03T05:00:00.000000000Z"),
        ):
            with patch(
                "quantlab_core.market_data.urlopen",
                return_value=Response(
                    {
                        "symbol": "SPY",
                        "bars": [
                            {
                                "t": timestamp,
                                "o": 100,
                                "h": 102,
                                "l": 99,
                                "c": 101,
                                "v": 10,
                                "n": 1,
                                "vw": 101,
                            }
                        ],
                        "next_page_token": None,
                    }
                ),
            ):
                bars = provider._get_daily_bars("SPY", session, session, "raw")
            self.assertEqual(tuple(bars), (session,))

    def test_alpaca_rejects_non_midnight_bar_that_crosses_new_york_date(self):
        class Response:
            def __init__(self, timestamp):
                self.timestamp = timestamp

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(
                    {
                        "symbol": "SPY",
                        "bars": [
                            {
                                "t": self.timestamp,
                                "o": 100,
                                "h": 102,
                                "l": 99,
                                "c": 101,
                                "v": 10,
                                "n": 1,
                                "vw": 101,
                            }
                        ],
                        "next_page_token": None,
                    }
                ).encode()

        for timestamp in (
            "2024-01-04T00:30:00Z",
            "2024-01-04T05:00:00.000000001Z",
            "2024-01-03T23:00:00.0000001-06:00",
        ):
            with (
                self.subTest(timestamp=timestamp),
                patch("quantlab_core.market_data.urlopen", return_value=Response(timestamp)),
                self.assertRaisesRegex(ValueError, "invalid Alpaca daily record"),
            ):
                AlpacaMarketDataProvider("key", "secret")._get_daily_bars(
                    "SPY", date(2024, 1, 4), date(2024, 1, 4), "raw"
                )

    def test_alpaca_rejects_invalid_schema_or_repeated_pagination(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        provider = AlpacaMarketDataProvider("key", "secret")
        with patch(
            "quantlab_core.market_data.urlopen",
            return_value=Response(
                {
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-02T00:00:00Z", "o": 1}],
                    "next_page_token": None,
                }
            ),
        ):
            with self.assertRaisesRegex(ValueError, "invalid Alpaca daily record"):
                provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))
        for vwap in (float("nan"), float("inf"), -float("inf")):
            with (
                self.subTest(vwap=vwap),
                patch(
                    "quantlab_core.market_data.urlopen",
                    return_value=Response({
                        "symbol": "SPY",
                        "bars": [{"t": "2024-01-02T05:00:00Z", "o": 100, "h": 102,
                                  "l": 99, "c": 101, "v": 10, "n": 1, "vw": vwap}],
                        "next_page_token": None,
                    }),
                ),
                self.assertRaisesRegex(ValueError, "invalid Alpaca daily record"),
            ):
                provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))

        valid_record = {
            "t": "2024-01-02T05:00:00Z",
            "o": 100,
            "h": 102,
            "l": 99,
            "c": 101,
            "v": 10,
            "n": 1,
            "vw": 101,
        }
        valid_payload = {
            "symbol": "SPY", "currency": "USD", "bars": [valid_record],
            "next_page_token": None,
        }
        with patch(
            "quantlab_core.market_data.urlopen", return_value=Response(valid_payload)
        ):
            self.assertEqual(
                tuple(provider._get_daily_bars("SPY", date(2024, 1, 2), date(2024, 1, 2), "raw")),
                (date(2024, 1, 2),),
            )

        without_n = {key: value for key, value in valid_record.items() if key != "n"}
        without_vw = {key: value for key, value in valid_record.items() if key != "vw"}
        schema_cases = [
            (
                "missing symbol",
                {key: value for key, value in valid_payload.items() if key != "symbol"},
                "invalid Alpaca response",
            ),
            ("wrong symbol", {**valid_payload, "symbol": "QQQ"}, "invalid Alpaca response"),
            (
                "non-USD currency", {**valid_payload, "currency": "EUR"},
                "invalid Alpaca response",
            ),
            (
                "missing n", {**valid_payload, "bars": [without_n]},
                "invalid Alpaca daily record",
            ),
            (
                "missing vw", {**valid_payload, "bars": [without_vw]},
                "invalid Alpaca daily record",
            ),
            (
                "non-integer n", {**valid_payload, "bars": [{**valid_record, "n": 1.5}]},
                "invalid Alpaca daily record",
            ),
            (
                "boolean n", {**valid_payload, "bars": [{**valid_record, "n": True}]},
                "invalid Alpaca daily record",
            ),
            (
                "negative n", {**valid_payload, "bars": [{**valid_record, "n": -1}]},
                "invalid Alpaca daily record",
            ),
            (
                "out-of-range n", {**valid_payload, "bars": [{**valid_record, "n": 2**63}]},
                "invalid Alpaca daily record",
            ),
            (
                "negative volume count", {**valid_payload, "bars": [{**valid_record, "v": -1}]},
                "invalid Alpaca daily record",
            ),
            (
                "out-of-range volume count",
                {**valid_payload, "bars": [{**valid_record, "v": 2**63}]},
                "invalid Alpaca daily record",
            ),
        ]
        for label, payload, error in schema_cases:
            with (
                self.subTest(schema=label),
                patch("quantlab_core.market_data.urlopen", return_value=Response(payload)),
                self.assertRaisesRegex(ValueError, error),
            ):
                provider._get_daily_bars("SPY", date(2024, 1, 2), date(2024, 1, 2), "raw")
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response({"symbol": "SPY", "bars": [], "next_page_token": "same"}),
                Response({"symbol": "SPY", "bars": [], "next_page_token": "same"}),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "pagination token"):
                provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))

    def test_alpaca_auth_headers_are_not_forwarded_by_redirects(self):
        api_key, secret_key = "sentinel-api-key", "sentinel-secret-key"
        with patch("quantlab_core.market_data.urlopen") as fetch:
            fetch.return_value.__enter__.return_value.read.side_effect = [
                b'{"symbol": "SPY", "bars": [], "next_page_token": null}',
                b'{"symbol": "SPY", "bars": [], "next_page_token": null}',
                b'{"corporate_actions": {}, "next_page_token": null}',
            ]
            AlpacaMarketDataProvider(api_key, secret_key).get_daily(
                "SPY", date(2024, 1, 2), date(2024, 1, 2)
            )
        self.assertEqual(fetch.call_count, 3)
        for call in fetch.call_args_list:
            request = call.args[0]
            self.assertEqual(request.get_header("Apca-api-key-id"), api_key)
            self.assertEqual(request.get_header("Apca-api-secret-key"), secret_key)
            for status in (301, 302, 303, 307, 308):
                with self.subTest(url=request.full_url, status=status):
                    redirected = HTTPRedirectHandler().redirect_request(
                        request, None, status, "Moved", {}, "https://redirect.example.invalid/"
                    )
                    self.assertIsNone(redirected.get_header("Apca-api-key-id"))
                    self.assertIsNone(redirected.get_header("Apca-api-secret-key"))

    def test_alpaca_rejects_unknown_feed_and_sanitizes_request_errors(self):
        with self.assertRaisesRegex(ValueError, "unsupported Alpaca"):
            AlpacaMarketDataProvider("key", "secret", feed="default")
        with patch("quantlab_core.market_data.urlopen", side_effect=RuntimeError("secret")):
            with self.assertRaisesRegex(RuntimeError, "request failed") as error:
                AlpacaMarketDataProvider("key", "secret").get_daily(
                    "SPY", date(2024, 1, 2), date(2024, 1, 2)
                )
        self.assertNotIn("secret", str(error.exception))

    def test_alpaca_action_query_uses_utc_date_not_host_local_date(self):
        class LocalDate(date):
            @classmethod
            def today(cls):
                return cls(2024, 7, 2)

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                current = datetime(2024, 7, 3, 4, 30, tzinfo=timezone.utc)
                return current if tz is None else current.astimezone(tz)

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return b'{"corporate_actions": {}, "next_page_token": null}'

        with (
            patch("quantlab_core.market_data.date", LocalDate),
            patch("quantlab_core.market_data.datetime", FrozenDateTime),
            patch("quantlab_core.market_data.urlopen", return_value=Response()) as fetch,
        ):
            AlpacaMarketDataProvider("key", "secret")._get_corporate_actions(
                "SPY", date(2024, 7, 1), date(2024, 7, 2)
            )

        request = fetch.call_args.args[0]
        self.assertEqual(
            parse_qs(urlparse(request.full_url).query)["end"], ["2024-07-03"]
        )

    def test_alpaca_maps_raw_corporate_actions_and_paginates(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        actions = [
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "symbol": "SPY",
                "cusip": "123456789",
                "rate": 0.1,
                "special": False,
                "foreign": False,
                "process_date": date.today().isoformat(),
                "ex_date": "2024-01-03",
                "currency": "USD",
                "isin": "US1234567890",
                "sub_type": "interest",
            },
            {
                "id": "00000000-0000-0000-0000-000000000002",
                "symbol": "SPY",
                "cusip": "123456789",
                "rate": 0.2,
                "special": False,
                "foreign": False,
                "process_date": date.today().isoformat(),
                "ex_date": "2024-01-03",
                "currency": "USD",
            },
            {
                "id": "00000000-0000-0000-0000-000000000003",
                "symbol": "SPY",
                "cusip": "123456789",
                "new_rate": 3,
                "old_rate": 2,
                "process_date": date.today().isoformat(),
                "ex_date": "2024-01-03",
            },
            {
                "id": "00000000-0000-0000-0000-000000000007",
                "symbol": "SPY",
                "cusip": "123456789",
                "new_rate": 1,
                "old_rate": 2,
                "process_date": date.today().isoformat(),
                "ex_date": "2024-01-03",
            },
        ]
        responses = [
            Response(
                {
                    "symbol": "SPY",
                    "bars": [
                        {
                            "t": "2024-01-03T05:00:00Z",
                            "o": 100,
                            "h": 102,
                            "l": 99,
                            "c": 101,
                            "v": 10,
                            "n": 1,
                            "vw": 101,
                        }
                    ],
                    "next_page_token": None,
                }
            ),
            Response(
                {
                    "symbol": "SPY",
                    "bars": [
                        {"t": "2024-01-03T05:00:00Z", "o": 99, "h": 101,
                         "l": 98, "c": 100, "v": 11, "n": 1, "vw": 100}
                    ],
                    "next_page_token": None,
                }
            ),
            Response(
                {
                    "corporate_actions": {"cash_dividends": actions[:1]},
                    "next_page_token": "actions-page-2",
                }
            ),
            Response(
                {
                    "corporate_actions": {
                        "cash_dividends": actions[1:2],
                        "forward_splits": actions[2:],
                    },
                    "next_page_token": None,
                }
            ),
        ]
        with patch("quantlab_core.market_data.urlopen", side_effect=responses) as fetch:
            bars = AlpacaMarketDataProvider("key", "secret").get_daily(
                "SPY", date(2024, 1, 3), date(2024, 1, 3)
            )
        self.assertEqual((bars[0].open, bars[0].adjusted_open), (100, 99))
        self.assertEqual(bars[0].license,
                         "Alpaca historical bars feed=iex; adjustment=all; rights unverified")
        self.assertEqual(bars[0].corporate_actions_status, "snapshot")
        self.assertAlmostEqual(bars[0].dividend_cash, 0.3)
        self.assertAlmostEqual(bars[0].split_factor, 0.75)
        self.assertEqual(
            [(event.action_type, event.event_id) for event in bars[0].corporate_action_events],
            [
                ("cash_dividends", "00000000-0000-0000-0000-000000000001"),
                ("cash_dividends", "00000000-0000-0000-0000-000000000002"),
                ("forward_splits", "00000000-0000-0000-0000-000000000003"),
                ("forward_splits", "00000000-0000-0000-0000-000000000007"),
            ],
        )
        self.assertTrue(
            all(event.process_date == date.today() for event in bars[0].corporate_action_events)
        )
        self.assertTrue(
            all(
                event.effective_date == bars[0].session
                for event in bars[0].corporate_action_events
            )
        )
        self.assertEqual(
            bars[0].corporate_action_events[0].record_sha256,
            hashlib.sha256(
                json.dumps(actions[0], sort_keys=True, separators=(",", ":"), allow_nan=False)
                .encode("utf-8")
            ).hexdigest(),
        )
        self.assertEqual(
            set(bars[0].corporate_action_events[0].__dict__),
            {"event_id", "action_type", "process_date", "effective_date", "record_sha256"},
        )
        action_requests = [call.args[0] for call in fetch.call_args_list[2:]]
        self.assertEqual(len(action_requests), 2)
        first_query = parse_qs(urlparse(action_requests[0].full_url).query)
        second_query = parse_qs(urlparse(action_requests[1].full_url).query)
        self.assertEqual(first_query["data_quality"], ["complete"])
        self.assertEqual(first_query["start"], ["0001-01-01"])
        self.assertEqual(first_query["end"], [datetime.now(timezone.utc).date().isoformat()])
        self.assertNotIn("types", first_query)
        self.assertEqual(second_query["page_token"], ["actions-page-2"])
        self.assertNotIn("secret", action_requests[0].full_url)

    def test_alpaca_filters_supported_actions_by_effective_date(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(
                    {
                        "corporate_actions": {
                            "cash_dividends": [
                                {
                                    "id": "00000000-0000-0000-0000-000000000021",
                                    "symbol": "SPY",
                                    "cusip": "123456789",
                                    "rate": 0.1,
                                    "special": False,
                                    "foreign": False,
                                    "process_date": "2024-01-03",
                                    "ex_date": "2024-01-02",
                                    "currency": "USD",
                                },
                                {
                                    "id": "00000000-0000-0000-0000-000000000022",
                                    "symbol": "SPY",
                                    "cusip": "123456789",
                                    "rate": 0.25,
                                    "special": False,
                                    "foreign": False,
                                    "process_date": "2024-01-03",
                                    "ex_date": "2024-01-03",
                                    "currency": "USD",
                                },
                                {
                                    "id": "00000000-0000-0000-0000-000000000023",
                                    "symbol": "QQQ",
                                    "cusip": "123456789",
                                    "rate": 0.5,
                                    "special": False,
                                    "foreign": False,
                                    "process_date": "2024-01-03",
                                    "ex_date": "2024-01-03",
                                    "currency": "USD",
                                },
                            ]
                        },
                        "next_page_token": None,
                    }
                ).encode()

        session = date(2024, 1, 3)
        with patch("quantlab_core.market_data.urlopen", return_value=Response()):
            actions = AlpacaMarketDataProvider("key", "secret")._get_corporate_actions(
                "SPY", session, session
            )

        self.assertEqual(set(actions), {session})
        self.assertEqual(actions[session][0], 0.25)
        self.assertEqual(
            [event.event_id for event in actions[session][2]],
            ["00000000-0000-0000-0000-000000000022"],
        )

    def test_alpaca_incomplete_action_snapshot_is_blocked_from_backtest(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        bar_page = {
            "symbol": "SPY",
            "bars": [{"t": "2024-01-03T05:00:00Z", "o": 100, "h": 102,
                      "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101}],
            "next_page_token": None,
        }
        incomplete_actions = {
            "corporate_actions": {"cash_dividends": []},
            "next_page_token": None,
        }
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[Response(bar_page), Response(bar_page), Response(incomplete_actions)],
        ):
            bars = AlpacaMarketDataProvider("fixture-key", "fixture-secret").get_daily(
                "SPY", date(2024, 1, 3), date(2024, 1, 3)
            )

        self.assertEqual(bars[0].corporate_actions_status, "snapshot")
        self.assertEqual(bars[0].corporate_action_events, ())
        with self.assertRaisesRegex(ValueError, "corporate actions must be verified"):
            run_historical_backtest(bars, [], 1000, TransactionCostModel(0, 0))

    def test_alpaca_maps_reverse_split_using_raw_bar_session(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        session = date(2024, 1, 3)
        process_date = date(2024, 1, 4)
        split = {
            "id": "00000000-0000-0000-0000-000000000010",
            "symbol": "SPY", "old_cusip": "123456789",
            "new_cusip": "123456789", "new_rate": 1, "old_rate": 4,
            "process_date": process_date.isoformat(),
            "effective_date": session.isoformat(),
        }
        provider = AlpacaMarketDataProvider("key", "secret")
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response({
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-03T05:00:00Z", "o": 100, "h": 102,
                             "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101}],
                    "next_page_token": None,
                }),
                Response({
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-03T05:00:00Z", "o": 99, "h": 101,
                             "l": 98, "c": 100, "v": 11, "n": 1, "vw": 100}],
                    "next_page_token": None,
                }),
                Response({
                    "corporate_actions": {"reverse_splits": [split]},
                    "next_page_token": None,
                }),
            ],
        ):
            bars = provider.get_daily("SPY", session, session)

        self.assertEqual(bars[0].session, session)
        self.assertEqual(bars[0].split_factor, 0.25)
        self.assertEqual(bars[0].corporate_actions_status, "snapshot")
        self.assertEqual(bars[0].corporate_action_events[0].action_type, "reverse_splits")

        for new_symbol in ("", "spy"):
            response = Response({
                "corporate_actions": {"reverse_splits": [{**split, "new_symbol": new_symbol}]},
                "next_page_token": None,
            })
            with self.subTest(new_symbol=new_symbol), patch(
                "quantlab_core.market_data.urlopen", return_value=response
            ):
                actions = provider._get_corporate_actions("SPY", session, session)
                self.assertEqual(actions[session][1], 0.25)

        renamed = Response({
            "corporate_actions": {"reverse_splits": [{**split, "new_symbol": "NEW"}]},
            "next_page_token": None,
        })
        with patch("quantlab_core.market_data.urlopen", return_value=renamed):
            for ticker in ("SPY", "NEW"):
                with self.subTest(ticker=ticker), self.assertRaisesRegex(ValueError, "ambiguous"):
                    provider._get_corporate_actions(ticker, session, session)
            self.assertEqual(provider._get_corporate_actions("QQQ", session, session), {})
            self.assertEqual(provider._get_corporate_actions("NEW", process_date, process_date), {})

        for new_symbol in (None, " ", 123):
            response = Response({
                "corporate_actions": {"reverse_splits": [{**split, "new_symbol": new_symbol}]},
                "next_page_token": None,
            })
            with (
                self.subTest(new_symbol=new_symbol),
                patch("quantlab_core.market_data.urlopen", return_value=response),
                self.assertRaisesRegex(ValueError, "ambiguous"),
            ):
                provider._get_corporate_actions("SPY", session, session)

    def test_alpaca_maps_usd_capital_gains_distribution_as_gross_cash(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        session = date(2024, 1, 3)
        action = {
            "id": "00000000-0000-0000-0000-000000000011",
            "symbol": "SPY",
            "cusip": "123456789",
            "currency": "USD",
            "ex_date": session.isoformat(),
            "process_date": date.today().isoformat(),
            "long_term_rate": "0.12",
            "short_term_rate": "0.03",
        }
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response({
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-03T05:00:00Z", "o": 100, "h": 102,
                              "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101}],
                    "next_page_token": None,
                }),
                Response({
                    "symbol": "SPY",
                    "bars": [{"t": "2024-01-03T05:00:00Z", "o": 99, "h": 101,
                              "l": 98, "c": 100, "v": 11, "n": 1, "vw": 100}],
                    "next_page_token": None,
                }),
                Response({
                    "corporate_actions": {"capital_gains_distributions": [action]},
                    "next_page_token": None,
                }),
            ],
        ):
            bars = AlpacaMarketDataProvider("key", "secret").get_daily("SPY", session, session)

        self.assertEqual(bars[0].corporate_actions_status, "snapshot")
        self.assertAlmostEqual(bars[0].dividend_cash, 0.15)
        self.assertEqual(
            bars[0].corporate_action_events[0].action_type,
            "capital_gains_distributions",
        )

        single_rate_action = {
            key: value for key, value in action.items() if key != "long_term_rate"
        }
        with patch(
            "quantlab_core.market_data.urlopen",
            return_value=Response({
                "corporate_actions": {"capital_gains_distributions": [single_rate_action]},
                "next_page_token": None,
            }),
        ):
            single_rate = AlpacaMarketDataProvider("key", "secret")._get_corporate_actions(
                "SPY", session, session
            )
        self.assertAlmostEqual(single_rate[session][0], 0.03)

        invalid_actions = (
            {key: value for key, value in action.items()
             if key not in {"long_term_rate", "short_term_rate"}},
            {**action, "currency": "CAD"},
            {**action, "long_term_rate": "-0.03", "short_term_rate": "0.12"},
        )
        for invalid in invalid_actions:
            with self.subTest(invalid=invalid):
                with patch(
                    "quantlab_core.market_data.urlopen",
                    return_value=Response({
                        "corporate_actions": {"capital_gains_distributions": [invalid]},
                        "next_page_token": None,
                    }),
                ):
                    with self.assertRaisesRegex(ValueError, "invalid or ambiguous"):
                        AlpacaMarketDataProvider("key", "secret")._get_corporate_actions(
                            "SPY", session, session
                        )

    def test_alpaca_rejects_malformed_corporate_action_symbols(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        for index, symbols in enumerate((
            {"symbol": ""},
            {"symbol": " "},
            {"symbol": "QQQ", "new_symbol": "SPY"},
            {"symbol": "SPY", "source_symbol": "QQQ"},
        )):
            event = {
                "id": f"00000000-0000-0000-0000-{index + 20:012d}",
                **symbols,
                "cusip": "123456789",
                "rate": 0.1,
                "special": False,
                "foreign": False,
                "process_date": date.today().isoformat(),
                "ex_date": "2024-01-03",
                "currency": "USD",
            }
            response = Response(
                {"corporate_actions": {"cash_dividends": [event]}, "next_page_token": None}
            )
            with self.subTest(symbols=symbols), patch(
                "quantlab_core.market_data.urlopen", return_value=response
            ):
                with self.assertRaisesRegex(ValueError, "invalid or ambiguous"):
                    AlpacaMarketDataProvider("key", "secret")._get_corporate_actions(
                        "SPY", date(2024, 1, 3), date(2024, 1, 3)
                    )

    def test_alpaca_rejects_revised_or_unsupported_corporate_actions(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        raw_bars = Response(
            {
                "symbol": "SPY",
                "bars": [
                    {
                        "t": "2024-01-03T05:00:00Z", "o": 100, "h": 102,
                        "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101,
                    }
                ],
                "next_page_token": None,
            }
        )
        adjusted_bars = Response(
            {
                "symbol": "SPY",
                "bars": [
                    {
                        "t": "2024-01-03T05:00:00Z", "o": 99, "h": 101,
                        "l": 98, "c": 100, "v": 11, "n": 1, "vw": 100,
                    }
                ],
                "next_page_token": None,
            }
        )
        original = {
            "id": "ab000000-0000-0000-0000-000000000004",
            "symbol": "SPY",
            "cusip": "123456789",
            "rate": 0.1,
            "special": False,
            "foreign": False,
            "process_date": date.today().isoformat(),
            "ex_date": "2024-01-03",
            "currency": "USD",
        }
        revised = {**original, "id": original["id"].upper(), "rate": 0.2}
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                raw_bars,
                adjusted_bars,
                Response(
                    {"corporate_actions": {"cash_dividends": [original]}, "next_page_token": "p2"}
                ),
                Response(
                    {"corporate_actions": {"cash_dividends": [revised]}, "next_page_token": None}
                ),
            ],
        ) as fetch:
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                AlpacaMarketDataProvider("key", "secret").get_daily(
                    "SPY", date(2024, 1, 3), date(2024, 1, 3)
                )
        action_urls = [urlparse(call.args[0].full_url) for call in fetch.call_args_list[2:]]
        self.assertEqual(
            [(url.path, parse_qs(url.query).get("page_token")) for url in action_urls],
            [("/v1/corporate-actions", None), ("/v1/corporate-actions", ["p2"])],
        )

    def test_alpaca_checks_unsupported_action_overlap_with_nested_schema(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        original = {
            "id": "00000000-0000-0000-0000-000000000004",
            "symbol": "SPY",
            "cusip": "123456789",
            "rate": 0.1,
            "special": False,
            "foreign": False,
            "process_date": date.today().isoformat(),
            "ex_date": "2024-01-03",
            "currency": "USD",
        }
        bars = Response(
            {
                "symbol": "SPY",
                "bars": [
                    {
                        "t": "2024-01-03T05:00:00Z", "o": 100, "h": 102,
                        "l": 99, "c": 101, "v": 10, "n": 1, "vw": 101,
                    }
                ],
                "next_page_token": None,
            }
        )
        adjusted_bars = Response(
            {
                "symbol": "SPY",
                "bars": [
                    {
                        "t": "2024-01-03T05:00:00Z", "o": 99, "h": 101,
                        "l": 98, "c": 100, "v": 11, "n": 1, "vw": 100,
                    }
                ],
                "next_page_token": None,
            }
        )
        event = {
            "id": "00000000-0000-0000-0000-000000000008",
            "process_date": date.today().isoformat(),
            "effective_date": "2024-01-02",
            "symbol": "QQQ",
            "cusip": "987654321",
            "stock_movements": [
                {"symbol": "SPY", "cusip": "123456789", "new_rate": 1, "source_rate": 1}
            ],
        }
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                bars,
                adjusted_bars,
                Response(
                    {"corporate_actions": {"reorganizations": [event]}, "next_page_token": None}
                ),
            ],
        ):
            result = AlpacaMarketDataProvider("key", "secret").get_daily(
                "SPY", date(2024, 1, 3), date(2024, 1, 3)
            )
        self.assertEqual(result[0].dividend_cash, 0)

        event["effective_date"] = "2024-01-03"
        event["ex_date"] = "2024-01-02"
        session = date(2024, 1, 3)
        provider = AlpacaMarketDataProvider("key", "secret")
        page = {"corporate_actions": {"reorganizations": [event]}, "next_page_token": None}
        with patch("quantlab_core.market_data.urlopen", return_value=Response(page)):
            self.assertEqual(provider._get_corporate_actions("IWM", session, session), {})
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response(
                    {
                        "symbol": "SPY",
                        "bars": [
                            {
                                "t": "2024-01-03T05:00:00Z",
                                "o": 100,
                                "h": 102,
                                "l": 99,
                                "c": 101,
                                "v": 10,
                                "n": 1,
                                "vw": 101,
                            }
                        ],
                        "next_page_token": None,
                    }
                ),
                adjusted_bars,
                Response(
                    {"corporate_actions": {"reorganizations": [event]}, "next_page_token": None}
                ),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                AlpacaMarketDataProvider("key", "secret").get_daily(
                    "SPY", date(2024, 1, 3), date(2024, 1, 3)
                )

        for movements in ({}, [{}], [{"symbol": 123}]):
            malformed = {**event, "stock_movements": movements}
            response = Response({
                "corporate_actions": {"reorganizations": [malformed]}, "next_page_token": None,
            })
            with (
                self.subTest(movements=movements),
                patch("quantlab_core.market_data.urlopen", return_value=response),
                self.assertRaisesRegex(ValueError, "ambiguous"),
            ):
                provider._get_corporate_actions("SPY", session, session)

        for currency in (None, "", "EUR"):
            dividend = {**original, "currency": currency}
            with patch(
                "quantlab_core.market_data.urlopen",
                side_effect=[
                    Response(
                        {
                            "symbol": "SPY",
                            "bars": [
                                {
                                    "t": "2024-01-03T05:00:00Z",
                                    "o": 100,
                                    "h": 102,
                                    "l": 99,
                                    "c": 101,
                                    "v": 10,
                                    "n": 1,
                                    "vw": 101,
                                }
                            ],
                            "next_page_token": None,
                        }
                    ),
                    adjusted_bars,
                    Response(
                        {
                            "corporate_actions": {"cash_dividends": [dividend]},
                            "next_page_token": None,
                        }
                    ),
                ],
            ):
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    AlpacaMarketDataProvider("key", "secret").get_daily(
                        "SPY", date(2024, 1, 3), date(2024, 1, 3)
                    )

        unit_split = {
            "id": "00000000-0000-0000-0000-000000000006",
            "old_symbol": "SPY",
            "old_cusip": "123456789",
            "old_rate": 1,
            "new_symbol": "SPY",
            "new_cusip": "123456789",
            "new_rate": 1,
            "alternate_symbol": "SPY.WS",
            "alternate_cusip": "987654321",
            "alternate_rate": 1,
            "process_date": "2024-01-02",
            "effective_date": "2024-01-03",
        }
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response(
                    {
                        "symbol": "SPY",
                        "bars": [
                            {
                                "t": "2024-01-03T05:00:00Z",
                                "o": 100,
                                "h": 102,
                                "l": 99,
                                "c": 101,
                                "v": 10,
                                "n": 1,
                                "vw": 101,
                            }
                        ],
                        "next_page_token": None,
                    }
                ),
                adjusted_bars,
                Response(
                    {"corporate_actions": {"unit_splits": [unit_split]}, "next_page_token": None}
                ),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                AlpacaMarketDataProvider("key", "secret").get_daily(
                    "SPY", date(2024, 1, 3), date(2024, 1, 3)
                )

        unsupported = {
            **original,
            "id": "00000000-0000-0000-0000-000000000005",
        }
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response(
                    {
                        "symbol": "SPY",
                        "bars": [
                            {
                                "t": "2024-01-03T05:00:00Z",
                                "o": 100,
                                "h": 102,
                                "l": 99,
                                "c": 101,
                                "v": 10,
                                "n": 1,
                                "vw": 101,
                            }
                        ],
                        "next_page_token": None,
                    }
                ),
                adjusted_bars,
                Response(
                    {
                        "corporate_actions": {"stock_dividends": [unsupported]},
                        "next_page_token": None,
                    }
                ),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                AlpacaMarketDataProvider("key", "secret").get_daily(
                    "SPY", date(2024, 1, 3), date(2024, 1, 3)
                )


if __name__ == "__main__":
    unittest.main()
