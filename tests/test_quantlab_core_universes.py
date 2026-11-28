import unittest
from datetime import date

from quantlab_core import (
    DEFAULT_ETF_ELIGIBILITY_RULE,
    DEFAULT_ETF_INSTRUMENTS,
    DEFAULT_ETF_UNIVERSE_ID,
    DEFAULT_ETF_UNIVERSE_VERSION,
    DailyOHLCV,
    build_point_in_time_features,
    default_etf_symbols_for_session,
    default_etf_universe_snapshot,
    previous_xnys_session,
)


class DefaultETFUniverseTests(unittest.TestCase):
    def test_snapshot_records_fixed_version_rule_and_issuer_sources(self):
        snapshot = default_etf_universe_snapshot()
        self.assertEqual(snapshot["universe_id"], DEFAULT_ETF_UNIVERSE_ID)
        self.assertEqual(snapshot["version"], DEFAULT_ETF_UNIVERSE_VERSION)
        self.assertEqual(snapshot["eligibility_rule"], DEFAULT_ETF_ELIGIBILITY_RULE)
        self.assertEqual(
            {item["symbol"] for item in snapshot["instruments"]},
            {instrument.symbol for instrument in DEFAULT_ETF_INSTRUMENTS},
        )
        self.assertTrue(
            all(item["source_url"].startswith("https://") for item in snapshot["instruments"])
        )

    def test_default_membership_begins_on_issuer_inception_session(self):
        self.assertEqual(DEFAULT_ETF_UNIVERSE_ID, "core-etfs-v1")
        for instrument in DEFAULT_ETF_INSTRUMENTS:
            with self.subTest(symbol=instrument.symbol):
                self.assertNotIn(
                    instrument.symbol,
                    default_etf_symbols_for_session(previous_xnys_session(instrument.inception_date)),
                )
                self.assertIn(
                    instrument.symbol,
                    default_etf_symbols_for_session(instrument.inception_date),
                )

    def test_all_members_are_eligible_after_the_last_inception(self):
        self.assertEqual(
            default_etf_symbols_for_session(date(2024, 1, 2)),
            ("AGG", "EEM", "EFA", "IWM", "SPY", "TLT"),
        )

    def test_membership_requires_an_xnys_session(self):
        with self.assertRaisesRegex(ValueError, "XNYS"):
            default_etf_symbols_for_session(date(2024, 1, 6))

    def test_missing_eligible_bars_fail_closed_without_backfill(self):
        session = date(2024, 1, 2)
        spy = DailyOHLCV(
            "SPY", session, 100, 101, 99, 100, 100,
            adjusted_open=100, adjusted_high=101, adjusted_low=99,
            adjusted_close=100, adjusted_volume=100,
        )
        membership = {session: default_etf_symbols_for_session(session)}
        with self.assertRaisesRegex(ValueError, "eligible symbol missing same-session bar"):
            build_point_in_time_features((spy,), membership)


if __name__ == "__main__":
    unittest.main()
