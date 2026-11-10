from __future__ import annotations

import argparse
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import urlopen


class _AssetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "script" and attributes.get("src"):
            self.urls.append(attributes["src"])
        elif tag == "link" and "stylesheet" in (attributes.get("rel") or "").lower().split():
            if attributes.get("href"):
                self.urls.append(attributes["href"])


def verify_static_assets(static_export: Path, homepage: Path, base_url: str) -> int:
    root = static_export.resolve(strict=True)
    parser = _AssetParser()
    parser.feed(homepage.read_text(encoding="utf-8"))
    count = 0

    for url in parser.urls:
        parsed = urlsplit(url)
        if parsed.scheme or parsed.netloc or not parsed.path:
            continue
        source = (root / unquote(parsed.path.lstrip("/"))).resolve(strict=True)
        source.relative_to(root)
        with urlopen(urljoin(base_url.rstrip("/") + "/", url), timeout=5) as response:
            actual = response.read()
        expected = source.read_bytes()
        if actual != expected:
            raise ValueError(f"Installed app served different bytes for static asset {url!r}")
        count += 1

    if not count:
        raise ValueError("homepage references no local static assets")
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("static_export", type=Path)
    parser.add_argument("homepage", type=Path)
    parser.add_argument("base_url")
    args = parser.parse_args()
    count = verify_static_assets(args.static_export, args.homepage, args.base_url)
    print(f"PASS: installed app served {count} referenced local static assets")


if __name__ == "__main__":
    main()
