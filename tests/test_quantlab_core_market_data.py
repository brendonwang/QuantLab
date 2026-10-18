import json
import unittest
from datetime import date, datetime
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from quantlab_core import (
    AlpacaMarketDataProvider,
    DailyOHLCV,
    FixtureMarketDataProvider,
    Instrument,
    TiingoMarketDataProvider,
    Universe,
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
            {"close": 10**1000},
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
        self.assertEqual(result, provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 3)))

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
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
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

        with patch("quantlab_core.market_data.urlopen", return_value=Response()) as fetch:
            result = TiingoMarketDataProvider("secret-token").get_daily(
                "spy", date(2024, 1, 2), date(2024, 1, 3)
            )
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

    def test_alpaca_uses_trading_headers_explicit_feed_and_validates_pagination(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return json.dumps(self.payload).encode()

        pages = [
            {
                "bars": [
                    {"t": "2024-01-03T05:00:00Z", "o": 101, "h": 103, "l": 100, "c": 102, "v": 12}
                ],
                "next_page_token": "page-2",
            },
            {
                "bars": [
                    {"t": "2024-01-02T05:00:00Z", "o": 99, "h": 102, "l": 98, "c": 101, "v": 10}
                ],
                "next_page_token": None,
            },
        ]
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[Response(page) for page in pages],
        ) as fetch:
            result = AlpacaMarketDataProvider("key", "secret").get_daily(
                "spy", date(2024, 1, 2), date(2024, 1, 3)
            )
        self.assertEqual([bar.session for bar in result], [date(2024, 1, 2), date(2024, 1, 3)])
        self.assertEqual(
            (result[0].provider, result[0].license),
            ("Alpaca", "Alpaca historical bars feed=iex; rights unverified"),
        )
        first, second = (call.args[0] for call in fetch.call_args_list)
        self.assertEqual(first.get_header("Apca-api-key-id"), "key")
        self.assertEqual(first.get_header("Apca-api-secret-key"), "secret")
        self.assertNotIn("secret", first.full_url)
        first_query = parse_qs(urlparse(first.full_url).query)
        second_query = parse_qs(urlparse(second.full_url).query)
        self.assertEqual(first_query["feed"], ["iex"])
        self.assertEqual(first_query["adjustment"], ["raw"])
        self.assertEqual(second_query["page_token"], ["page-2"])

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
                    "bars": [{"t": "2024-01-02T00:00:00Z", "o": 1}],
                    "next_page_token": None,
                }
            ),
        ):
            with self.assertRaisesRegex(ValueError, "invalid Alpaca daily record"):
                provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))
        with patch(
            "quantlab_core.market_data.urlopen",
            side_effect=[
                Response({"bars": [], "next_page_token": "same"}),
                Response({"bars": [], "next_page_token": "same"}),
            ],
        ):
            with self.assertRaisesRegex(ValueError, "pagination token"):
                provider.get_daily("SPY", date(2024, 1, 2), date(2024, 1, 2))

    def test_alpaca_rejects_unknown_feed_and_sanitizes_request_errors(self):
        with self.assertRaisesRegex(ValueError, "unsupported Alpaca"):
            AlpacaMarketDataProvider("key", "secret", feed="default")
        with patch("quantlab_core.market_data.urlopen", side_effect=RuntimeError("secret")):
            with self.assertRaisesRegex(RuntimeError, "request failed") as error:
                AlpacaMarketDataProvider("key", "secret").get_daily(
                    "SPY", date(2024, 1, 2), date(2024, 1, 2)
                )
        self.assertNotIn("secret", str(error.exception))


if __name__ == "__main__":
    unittest.main()
