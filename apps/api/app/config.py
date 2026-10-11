import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path

    @property
    def database_path(self) -> Path:
        return self.data_dir / "quantlab.db"

    @property
    def market_data_dir(self) -> Path:
        return self.data_dir / "market-data"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def datasets_dir(self) -> Path:
        return self.data_dir / "datasets"

    @property
    def experiments_dir(self) -> Path:
        return self.data_dir / "experiments"

    @property
    def backtests_dir(self) -> Path:
        return self.data_dir / "backtests"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def imports_dir(self) -> Path:
        return self.data_dir / "imports"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def config_dir(self) -> Path:
        return self.data_dir / "config"

    def ensure_directories(self) -> None:
        for path in (
            self.data_dir,
            self.market_data_dir,
            self.models_dir,
            self.datasets_dir,
            self.experiments_dir,
            self.backtests_dir,
            self.reports_dir,
            self.exports_dir,
            self.imports_dir,
            self.logs_dir,
            self.config_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "Settings":
        configured = os.environ.get("QUANTLAB_DATA_DIR")
        if configured:
            return cls(Path(configured).expanduser().resolve())
        if sys.platform == "darwin":
            return cls((Path.home() / "Library" / "Application Support" / "QuantLab").resolve())
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        return cls((base.expanduser() / "QuantLab").resolve())
