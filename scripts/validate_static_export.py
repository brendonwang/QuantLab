from __future__ import annotations

import argparse
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


class _LocalReferences(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.references: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in {"href", "src"} and value:
                self.references.append(value)


def validate_static_export(root: Path) -> list[str]:
    root = root.resolve()
    if not (root / "index.html").is_file():
        return ["missing index.html"]

    errors: list[str] = []
    for page in sorted(root.rglob("*.html")):
        parser = _LocalReferences()
        parser.feed(page.read_text(encoding="utf-8"))
        for reference in parser.references:
            url = urlsplit(reference)
            if url.scheme or url.netloc or not url.path:
                continue
            relative = unquote(url.path).lstrip("/")
            target = (
                (root / relative).resolve()
                if url.path.startswith("/")
                else (page.parent / relative).resolve()
            )
            if target == root and not relative:
                target = root / "index.html"
            elif target.is_dir():
                target = target / "index.html"
            elif not target.suffix and target.with_suffix(".html").is_file():
                target = target.with_suffix(".html")
            if not target.is_relative_to(root) or not target.is_file():
                errors.append(f"{page.relative_to(root)}: missing local asset {reference}")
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
