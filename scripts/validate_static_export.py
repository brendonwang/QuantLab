from __future__ import annotations

import argparse
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

_CSS_COMMENTS = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_URL = re.compile(
    r"""url\(\s*(?:"(?P<double>[^"]*)"|'(?P<single>[^']*)'|(?P<bare>[^)]*?))\s*\)""",
    re.IGNORECASE,
)
_CSS_IMPORT = re.compile(
    r"""@import\s+(?:"(?P<double>[^"]+)"|'(?P<single>[^']+)')""", re.IGNORECASE
)


def _srcset_urls(value: str) -> list[str]:
    """Return candidate URLs while allowing commas inside unspaced URLs."""
    urls: list[str] = []
    position = 0
    while position < len(value):
        while position < len(value) and (value[position].isspace() or value[position] == ","):
            position += 1
        start = position
        while position < len(value) and not value[position].isspace():
            position += 1
        candidate = value[start:position]
        if not candidate:
            break

        trimmed = candidate.rstrip(",")
        if trimmed:
            urls.append(trimmed)
        if len(trimmed) != len(candidate):
            continue

        while position < len(value) and value[position] != ",":
            position += 1
        if position < len(value):
            position += 1
    return urls


def _css_references(source: str) -> list[str]:
    source = _CSS_COMMENTS.sub("", source)
    references: list[str] = []
    for match in _CSS_URL.finditer(source):
        reference = next(group for group in match.groups() if group is not None).strip()
        if reference:
            references.append(reference)
    for match in _CSS_IMPORT.finditer(source):
        reference = next(group for group in match.groups() if group is not None).strip()
        if reference:
            references.append(reference)
    return references


class _LocalReferences(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.references: list[str] = []
        self.inline_styles: list[str] = []
        self._inside_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in {"href", "src", "poster"} and value:
                self.references.append(value)
            elif name == "srcset" and value:
                self.references.extend(_srcset_urls(value))
            elif name == "style" and value:
                self.inline_styles.append(value)
        if tag == "style":
            self._inside_style = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._inside_style = False

    def handle_data(self, data: str) -> None:
        if self._inside_style:
            self.inline_styles.append(data)


def _is_missing_local_reference(root: Path, base: Path, reference: str) -> bool:
    url = urlsplit(reference.strip())
    if url.scheme or url.netloc or not url.path:
        return False

    relative = unquote(url.path).lstrip("/")
    target = (root / relative if url.path.startswith("/") else base / relative).resolve()
    if not target.is_relative_to(root):
        return True
    if target == root and not relative:
        target = root / "index.html"
    elif target.is_dir():
        target = target / "index.html"
    elif not target.suffix:
        html_target = target.with_suffix(".html")
        if html_target.is_relative_to(root) and html_target.is_file():
            target = html_target
    return not target.is_relative_to(root) or not target.is_file()


def validate_static_export(root: Path) -> list[str]:
    if root.is_symlink():
        return ["static export directory is a symlink"]
    root = root.resolve()
    symlinks = sorted(path for path in root.rglob("*") if path.is_symlink())
    if symlinks:
        return [f"{path.relative_to(root)}: symlink is not allowed" for path in symlinks]
    if not (root / "index.html").is_file():
        return ["missing index.html"]

    errors: list[str] = []
    for page in sorted(root.rglob("*.html")):
        parser = _LocalReferences()
        parser.feed(page.read_text(encoding="utf-8"))
        references = parser.references + [
            reference
            for inline_style in parser.inline_styles
            for reference in _css_references(inline_style)
        ]
        for reference in references:
            if _is_missing_local_reference(root, page.parent, reference):
                errors.append(f"{page.relative_to(root)}: missing local asset {reference}")

    for stylesheet in sorted(root.rglob("*.css")):
        for reference in _css_references(stylesheet.read_text(encoding="utf-8")):
            if _is_missing_local_reference(root, stylesheet.parent, reference):
                errors.append(f"{stylesheet.relative_to(root)}: missing local asset {reference}")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate a Next.js static export before packaging"
    )
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    errors = validate_static_export(args.directory)
    if errors:
        parser.error("; ".join(errors))
    print(f"Static export valid: {args.directory}")


if __name__ == "__main__":
    main()
