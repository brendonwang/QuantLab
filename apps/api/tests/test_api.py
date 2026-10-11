import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from app.main import StrategyVersion, _engines, _migrated_databases, app
from fastapi.testclient import TestClient
from quantlab_core import DailyOHLCV, ParquetMarketDataStore
from sqlalchemy import select, text
from sqlalchemy.orm import Session


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_data_dir = os.environ.get("QUANTLAB_DATA_DIR")
        os.environ["QUANTLAB_DATA_DIR"] = self.temp_dir.name
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        os.environ.pop("QUANTLAB_DATA_DIR", None)
        if self.old_data_dir is not None:
            os.environ["QUANTLAB_DATA_DIR"] = self.old_data_dir
        db_path = str((Path(self.temp_dir.name) / "quantlab.db").resolve())
        engine = _engines.pop(db_path, None)
        _migrated_databases.discard(db_path)
        if engine is not None:
            engine.dispose()
        self.temp_dir.cleanup()

    def test_strategy_lifecycle_and_initial_version(self):
        self.assertEqual(self.client.get("/api/health").json(), {"status": "ok"})
        created = self.client.post(
            "/api/strategies",
            json={"name": "Trend", "description": "Example", "config": {"window": 20}},
        )
        self.assertEqual(created.status_code, 201)
        strategy = created.json()
        self.assertEqual(strategy["name"], "Trend")
        self.assertFalse(strategy["archived"])
        self.assertEqual(self.client.get("/api/strategies").json(), [strategy])

        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            version = session.scalar(select(StrategyVersion))
            self.assertEqual((version.version, version.config), (1, {"window": 20}))
        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        self.assertEqual(revision, "0001_initial")

        archived = self.client.post(f"/api/strategies/{strategy['id']}/archive")
        self.assertTrue(archived.json()["archived"])
        self.assertEqual(self.client.post("/api/strategies/999/archive").status_code, 404)

    def test_rejects_unknown_fields_and_blank_name(self):
        self.assertEqual(
            self.client.post("/api/strategies", json={"name": " ", "config": {}}).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/api/strategies", json={"name": "x", "config": {}, "secret": "x"}
            ).status_code,
            422,
        )

    def test_strategy_config_defaults_to_empty_object(self):
        created = self.client.post("/api/strategies", json={"name": "Baseline"})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["config"], {})

    def test_market_data_read_round_trip_and_validation(self):
        bar = DailyOHLCV(
            "SPY",
            date(2024, 1, 2),
            10,
            12,
            9,
            11,
            100,
            "Fixture",
            "local only",
            9.5,
            11.5,
            8.5,
            10.5,
            95,
            0.25,
            2,
        )
        database = Path(self.temp_dir.name) / "market-data" / "market.duckdb"
        with ParquetMarketDataStore(database) as store:
            store.put((bar,))

        response = self.client.get("/api/market-data/spy?start=2024-01-01&end=2024-01-03")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {
                    "symbol": "SPY",
                    "session": "2024-01-02",
                    "open": 10,
                    "high": 12,
                    "low": 9,
                    "close": 11,
                    "volume": 100,
                    "provider": "Fixture",
                    "license": "local only",
                    "adjusted_open": 9.5,
                    "adjusted_high": 11.5,
                    "adjusted_low": 8.5,
                    "adjusted_close": 10.5,
                    "adjusted_volume": 95,
                    "dividend_cash": 0.25,
                    "split_factor": 2,
                }
            ],
        )
        self.assertEqual(
            self.client.get(
                "/api/market-data/bad%20symbol?start=2024-01-01&end=2024-01-03"
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.get("/api/market-data/SPY?start=2024-02-01&end=2024-01-01").status_code,
            422,
        )

    def test_market_data_ingest_mocked_and_missing_token(self):
        token = "private-test-token"
        bar = DailyOHLCV("SPY", date(2024, 1, 2), 10, 12, 9, 11, 100, "Mock", "local")
        with patch.dict(os.environ, {"TIINGO_API_TOKEN": token}):
            with patch("app.main.TiingoMarketDataProvider") as provider_type:
                provider_type.return_value.get_daily.return_value = (bar,)
                response = self.client.post(
                    "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03"
                )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["provider"], "Mock")
        provider_type.assert_called_once_with(token)

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TIINGO_API_TOKEN", None)
            missing = self.client.post(
                "/api/market-data/SPY/ingest?start=2024-01-01&end=2024-01-03"
            )
        self.assertEqual(missing.status_code, 503)
        self.assertNotIn(token, missing.text)

    def test_strategy_read_update_version_and_soft_delete(self):
        created = self.client.post(
            "/api/strategies", json={"name": "Trend", "config": {"window": 10}}
        )
        strategy_id = created.json()["id"]
        self.assertEqual(self.client.get(f"/api/strategies/{strategy_id}").status_code, 200)

        updated = self.client.patch(
            f"/api/strategies/{strategy_id}",
            json={"name": "Trend v2", "description": "Updated", "config": {"window": 20}},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["name"], "Trend v2")
        self.assertEqual(updated.json()["config"], {"window": 20})
        engine = _engines[str((Path(self.temp_dir.name) / "quantlab.db").resolve())]
        with Session(engine) as session:
            versions = session.scalars(
                select(StrategyVersion).order_by(StrategyVersion.version)
            ).all()
            self.assertEqual([version.version for version in versions], [1, 2])

        self.assertEqual(self.client.delete(f"/api/strategies/{strategy_id}").status_code, 200)
        self.assertEqual(self.client.get("/api/strategies").json(), [])
        self.assertEqual(self.client.delete("/api/strategies/999").status_code, 404)
        self.assertEqual(
            self.client.patch(f"/api/strategies/{strategy_id}", json={"name": " "}).status_code,
            404,
        )


if __name__ == "__main__":
    unittest.main()
