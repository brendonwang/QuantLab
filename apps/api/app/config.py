import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from app.credentials import get_credential


def _symlinked_path_component(path: Path, start: Path) -> Path | None:
    current = start
    for part in path.relative_to(start).parts:
        current /= part
        if current.is_symlink():
            if (
                sys.platform == "darwin"
                and current in (Path("/var"), Path("/tmp"))
                and current.resolve() == Path("/private") / current.name
            ):
                current = current.resolve()
                continue
            return current
    return None


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    development_frontend_origin: str | None = None
    alpaca_paper_api_key: str | None = field(default=None, repr=False)
    alpaca_paper_secret_key: str | None = field(default=None, repr=False)
    configured_data_dir: Path | None = field(default=None, repr=False, compare=False)

    @property
    def frontend_origins(self) -> tuple[str, ...]:
        origins = ["http://127.0.0.1:8765"]
        if self.development_frontend_origin:
            parsed = urlsplit(self.development_frontend_origin)
            hostname = parsed.hostname or ""
            port = parsed.port
            netloc = f"[{hostname}]:{port}" if ":" in hostname else f"{hostname}:{port}"
            if (
                parsed.scheme != "http"
                or hostname not in {"localhost", "127.0.0.1", "::1"}
                or port is None
                or not 1 <= port <= 65535
                or self.development_frontend_origin != f"http://{netloc}"
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("development frontend origin must be an explicit loopback origin")
            if self.development_frontend_origin not in origins:
                origins.append(self.development_frontend_origin)
        return tuple(origins)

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

    def validate_data_dir_path(self) -> None:
        configured_data_dir = self.configured_data_dir or self.data_dir
        home = Path.home()
        if home.is_symlink():
            symlink = home
        elif configured_data_dir.is_absolute() and configured_data_dir.is_relative_to(home):
            symlink = _symlinked_path_component(configured_data_dir, home)
        elif self.configured_data_dir is not None and configured_data_dir.is_absolute():
            symlink = _symlinked_path_component(configured_data_dir, Path("/"))
        else:
            symlink = configured_data_dir if configured_data_dir.is_symlink() else None
        if symlink:
            raise RuntimeError(f"refusing symlinked data directory: {symlink}")

    def ensure_directories(self) -> None:
        self.validate_data_dir_path()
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
            if path.is_symlink():
                raise RuntimeError(f"refusing symlinked data directory: {path}")
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Existing data roots survive upgrades; keep their contents private too.
        self.data_dir.chmod(0o700)

    @classmethod
    def from_env(cls) -> "Settings":
        configured = os.environ.get("QUANTLAB_DATA_DIR")
        development_frontend_origin = os.environ.get("QUANTLAB_DEV_FRONTEND_ORIGIN")
        alpaca_paper_api_key = get_credential("ALPACA_PAPER_API_KEY")
        alpaca_paper_secret_key = get_credential("ALPACA_PAPER_SECRET_KEY")
        if configured:
            configured_data_dir = Path(configured).expanduser()
            if not configured_data_dir.is_absolute():
                configured_data_dir = Path.cwd() / configured_data_dir
            return cls(
                configured_data_dir.resolve(),
                development_frontend_origin,
                alpaca_paper_api_key,
                alpaca_paper_secret_key,
                configured_data_dir,
            )
        if sys.platform == "darwin":
            configured_data_dir = Path.home() / "Library" / "Application Support" / "QuantLab"
            return cls(
                configured_data_dir.resolve(),
                development_frontend_origin,
                alpaca_paper_api_key,
                alpaca_paper_secret_key,
                configured_data_dir,
            )
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        configured_data_dir = base.expanduser() / "QuantLab"
        if not configured_data_dir.is_absolute():
            configured_data_dir = Path.cwd() / configured_data_dir
        return cls(
            configured_data_dir.resolve(),
            development_frontend_origin,
            alpaca_paper_api_key,
            alpaca_paper_secret_key,
            configured_data_dir,
        )
