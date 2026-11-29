from __future__ import annotations

import argparse
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import urlopen

if __package__:
    from .validate_static_export import _css_references, _srcset_urls
else:
    from validate_static_export import _css_references, _srcset_urls


_ASSET_LINK_RELS = {
    "stylesheet",
    "icon",
    "apple-touch-icon",
    "apple-touch-icon-precomposed",
    "mask-icon",
    "manifest",
    "preload",
    "modulepreload",
    "prefetch",
}


class _AssetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []
        self.inline_styles: list[str] = []
        self._inside_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag in {
            "script",
            "img",
            "source",
            "audio",
            "video",
            "track",
            "embed",
            "input",
        } and attributes.get("src"):
            self.urls.append(attributes["src"])
        if tag == "video" and attributes.get("poster"):
            self.urls.append(attributes["poster"])
        if tag == "object" and attributes.get("data"):
            self.urls.append(attributes["data"])
        rels = set((attributes.get("rel") or "").lower().split())
        if tag == "link" and rels & _ASSET_LINK_RELS and attributes.get("href"):
            self.urls.append(attributes["href"])
        if tag == "image":
            for attribute in ("href", "xlink:href"):
                if attributes.get(attribute):
                    self.urls.append(attributes[attribute])
        for attribute in ("srcset", "imagesrcset"):
            if attributes.get(attribute):
                self.urls.extend(_srcset_urls(attributes[attribute]))
        if attributes.get("style"):
            self.inline_styles.append(attributes["style"])
        if tag == "style":
            self._inside_style = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._inside_style = False

    def handle_data(self, data: str) -> None:
        if self._inside_style:
            self.inline_styles.append(data)


def verify_static_assets(static_export: Path, homepage: Path, base_url: str) -> int:
    root = static_export.resolve(strict=True)
    parser = _AssetParser()
    parser.feed(homepage.read_text(encoding="utf-8"))
    references = parser.urls + [
        reference
        for inline_style in parser.inline_styles
        for reference in _css_references(inline_style)
    ]
    count = 0
    parsed_stylesheets: set[tuple[str, str, str, str]] = set()

    def check_reference(reference: str, referring_url: str) -> None:
        nonlocal count
        reference = reference.strip()
        parsed = urlsplit(reference)
        if parsed.scheme or parsed.netloc or not parsed.path:
            return

        referring = urlsplit(referring_url)
        source_path = unquote(parsed.path)
        if parsed.path.startswith("/"):
            source_candidate = root / source_path.lstrip("/")
        else:
            referring_path = unquote(referring.path).lstrip("/")
            referring_directory = root / referring_path
            if not referring.path.endswith("/"):
                referring_directory = referring_directory.parent
            source_candidate = referring_directory / source_path
        source = source_candidate.resolve(strict=True)
        source.relative_to(root)

        asset_url = urljoin(referring_url, reference)
        asset_url_parts = urlsplit(asset_url)
        asset_url = asset_url_parts._replace(fragment="").geturl()
        with urlopen(asset_url, timeout=5) as response:
            actual = response.read()
            headers = getattr(response, "headers", None)
            get_content_type = getattr(headers, "get_content_type", None)
            content_type = get_content_type() if get_content_type else ""
        expected = source.read_bytes()
        if actual != expected:
            raise ValueError(f"Installed app served different bytes for static asset {reference!r}")
        count += 1

        asset_url_parts = urlsplit(asset_url)
        stylesheet_key = (
            asset_url_parts.scheme,
            asset_url_parts.netloc,
            asset_url_parts.path,
            asset_url_parts.query,
        )
        is_stylesheet = (
            Path(unquote(asset_url_parts.path)).suffix.lower() == ".css"
            or content_type == "text/css"
        )
        if is_stylesheet and stylesheet_key not in parsed_stylesheets:
            parsed_stylesheets.add(stylesheet_key)
            for nested_reference in _css_references(actual.decode("utf-8")):
                check_reference(nested_reference, asset_url)

    for reference in references:
        check_reference(reference, base_url.rstrip("/") + "/")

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
