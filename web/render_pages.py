"""Assemble HTML pages from layout + content fragments."""
from __future__ import annotations

from pathlib import Path

WEB = Path(__file__).resolve().parent
LAYOUT = (WEB / "templates" / "layout.html").read_text(encoding="utf-8")
PAGES = WEB / "pages"

ROUTES: dict[str, tuple[str, str, str]] = {
    "/": ("Overview", "", "overview"),
    "/console": ("Returns desk", "console-page", "console"),
    "/process": ("Process", "", "process"),
    "/explainability": ("Explainability", "", "explainability"),
    "/evals": ("Evals", "", "evals"),
    "/harness": ("Harness", "", "harness"),
}

NAV_KEYS = {
    "overview": "NAV_OVERVIEW",
    "console": "NAV_CONSOLE",
    "process": "NAV_PROCESS",
    "explainability": "NAV_EXPLAIN",
    "evals": "NAV_EVALS",
    "harness": "NAV_HARNESS",
}


def render(route: str) -> bytes | None:
    if route not in ROUTES:
        return None
    title, page_class, stem = ROUTES[route]
    content_path = PAGES / f"{stem}.html"
    if not content_path.is_file():
        return None
    content = content_path.read_text(encoding="utf-8")
    extra = ""
    if stem == "console":
        extra = '<script src="/static/js/console.js"></script>'
    html = LAYOUT
    html = html.replace("{{PAGE_TITLE}}", title)
    html = html.replace("{{PAGE_CLASS}}", page_class)
    html = html.replace("{{CONTENT}}", content)
    html = html.replace("{{EXTRA_SCRIPTS}}", extra)
    for key, placeholder in NAV_KEYS.items():
        attr = 'aria-current="page"' if key == stem else ""
        html = html.replace(f"{{{{{placeholder}}}}}", attr)
    return html.encode("utf-8")