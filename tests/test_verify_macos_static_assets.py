from __future__ import annotations

import sys
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import Mock, call

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import verify_macos_static_assets


def test_static_asset_verifier_rejects_homepage_without_local_assets(tmp_path: Path) -> None:
    static_export = tmp_path / "export"
    static_export.mkdir()
    homepage = tmp_path / "index.html"
    homepage.write_text('<script src="https://cdn.example/app.js"></script>', encoding="utf-8")

    with pytest.raises(ValueError, match="homepage references no local static assets"):
        verify_macos_static_assets.verify_static_assets(
            static_export, homepage, "http://127.0.0.1:8765"
        )


def test_static_asset_verifier_catches_broken_packaged_asset_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static_export = tmp_path / "export"
    static_export.mkdir()
    script = b"console.log('QuantLab');"
    stylesheet = b"body { color: black; }"
    (static_export / "app.js").write_bytes(script)
    (static_export / "app.css").write_bytes(stylesheet)
    homepage = tmp_path / "index.html"
    homepage.write_text(
        '<script src="/app.js"></script><link rel="stylesheet" href="/app.css">',
        encoding="utf-8",
    )
    (static_export / "index.html").write_bytes(homepage.read_bytes())
    base_url = "http://127.0.0.1:8765"

    urlopen = Mock(side_effect=[BytesIO(script), BytesIO(stylesheet)])
    monkeypatch.setattr(verify_macos_static_assets, "urlopen", urlopen)
    assert (static_export / "index.html").read_bytes() == homepage.read_bytes()
    assert verify_macos_static_assets.verify_static_assets(static_export, homepage, base_url) == 2
    assert urlopen.call_args_list == [
        call(f"{base_url}/app.js", timeout=5),
        call(f"{base_url}/app.css", timeout=5),
    ]

    broken_asset = HTTPError(f"{base_url}/app.css", 404, "Not Found", {}, BytesIO())
    monkeypatch.setattr(
        verify_macos_static_assets,
        "urlopen",
        Mock(side_effect=[BytesIO(script), broken_asset]),
    )
    with pytest.raises(HTTPError) as error:
        verify_macos_static_assets.verify_static_assets(static_export, homepage, base_url)
    assert error.value.code == 404

    monkeypatch.setattr(
        verify_macos_static_assets,
        "urlopen",
        Mock(side_effect=[BytesIO(b"<html>fallback</html>")]),
    )
    with pytest.raises(ValueError, match="served different bytes"):
        verify_macos_static_assets.verify_static_assets(static_export, homepage, base_url)
