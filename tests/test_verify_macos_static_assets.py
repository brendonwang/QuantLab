from __future__ import annotations

import sys
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, call
from urllib.error import HTTPError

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


def test_static_asset_verifier_checks_html_and_nested_css_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static_export = tmp_path / "export"
    files = {
        "favicon.ico": b"icon",
        "font.woff2": b"font",
        "hero.webp": b"hero",
        "hero-1x.webp": b"hero 1x",
        "hero-2x.webp": b"hero 2x",
        "preload-1x.webp": b"preload 1x",
        "preload-2x.webp": b"preload 2x",
        "images/background.webp": b"background",
        "css/app.css": (
            b'@import "theme.css"; .hero { background: url("../images/background.webp"); }'
        ),
        "css/theme.css": b'.icon { mask: url("theme.svg"); }',
        "css/theme.svg": b"svg",
    }
    for name, contents in files.items():
        path = static_export / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    homepage = tmp_path / "index.html"
    homepage.write_text(
        '<link rel="icon" href="/favicon.ico">'
        '<link rel="preload" href="/font.woff2" as="font">'
        '<link rel="preload" as="image" '
        'imagesrcset="/preload-1x.webp 1x, /preload-2x.webp 2x">'
        '<img src="/hero.webp" srcset="/hero-1x.webp 1x, /hero-2x.webp 2x">'
        '<link rel="stylesheet" href="/css/app.css">'
        '<img src="data:image/gif;base64,AAAA"><img src="https://cdn.example/remote.webp">',
        encoding="utf-8",
    )
    base_url = "http://127.0.0.1:8765"
    served = {f"{base_url}/{name}": contents for name, contents in files.items()}
    urlopen = Mock(side_effect=lambda url, timeout: BytesIO(served[url]))
    monkeypatch.setattr(verify_macos_static_assets, "urlopen", urlopen)

    assert (
        verify_macos_static_assets.verify_static_assets(static_export, homepage, base_url)
        == len(files)
    )
    assert {call_args.args[0] for call_args in urlopen.call_args_list} == set(served)


def test_static_asset_verifier_rejects_local_path_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static_export = tmp_path / "export"
    static_export.mkdir()
    (tmp_path / "outside.js").write_bytes(b"outside")
    homepage = tmp_path / "index.html"
    homepage.write_text('<script src="../outside.js"></script>', encoding="utf-8")
    urlopen = Mock()
    monkeypatch.setattr(verify_macos_static_assets, "urlopen", urlopen)

    with pytest.raises(ValueError):
        verify_macos_static_assets.verify_static_assets(
            static_export, homepage, "http://127.0.0.1:8765"
        )
    urlopen.assert_not_called()
