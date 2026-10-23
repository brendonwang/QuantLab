import tempfile
import unittest
from pathlib import Path

from app.main import enforce_local_api_origin
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient


class StaticFrontendCacheTests(unittest.TestCase):
    def test_html_is_not_stored_without_changing_asset_or_api_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            static_dir = Path(directory)
            (static_dir / "index.html").write_text("<main>QuantLab</main>", encoding="utf-8")
            css_path = static_dir / "_next" / "static" / "css" / "app.css"
            css_path.parent.mkdir(parents=True)
            css_path.write_text("main { color: black; }", encoding="utf-8")

            test_app = FastAPI()
            test_app.middleware("http")(enforce_local_api_origin)

            @test_app.get("/api/cache-policy")
            def cache_policy():
                return JSONResponse({"ok": True})

            test_app.mount("/", StaticFiles(directory=static_dir, html=True), name="web")

            with TestClient(test_app) as client:
                html = client.get("/")
                css = client.get("/_next/static/css/app.css")
                api = client.get("/api/cache-policy")

        self.assertEqual(html.status_code, 200)
        self.assertEqual(html.headers["cache-control"], "no-store")
        self.assertEqual(css.status_code, 200)
        self.assertNotIn("cache-control", css.headers)
        self.assertEqual(api.status_code, 200)
        self.assertNotIn("cache-control", api.headers)
