"""Assemble HTML pages from layout + content fragments."""
from __future__ import annotations

from pathlib import Path

WEB = Path(__file__).resolve().parent
LAYOUT = (WEB / "templates" / "layout.html").read_text(encoding="utf-8")
PAGES = WEB / "pages"

DESIGN_STEMS = {"process", "architecture", "evals", "harness", "adlc"}

ROUTES: dict[str, tuple[str, str, str]] = {
    "/": ("Overview", "", "overview"),
    "/console": ("Returns desk", "console-page", "console"),
    "/design/process": ("Process", "design-page", "process"),
    "/design/architecture": ("Architecture", "design-page", "architecture"),
    "/design/evals": ("Evals", "design-page", "evals"),
    "/design/harness": ("Harness", "design-page", "harness"),
    "/design/adlc": ("ADLC", "design-page", "adlc"),
}

LEGACY_REDIRECTS = {
    "/process": "/design/process",
    "/evals": "/design/evals",
    "/harness": "/design/harness",
    "/adlc": "/design/adlc",
    "/explainability": "/console?trace=1",
}

DESIGN_SUB_LINKS = [
    ("process", "Process", "/design/process"),
    ("architecture", "Architecture", "/design/architecture"),
    ("evals", "Evals", "/design/evals"),
    ("harness", "Harness", "/design/harness"),
    ("adlc", "ADLC", "/design/adlc"),
]


def legacy_redirect(path: str) -> str | None:
    return LEGACY_REDIRECTS.get(path)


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
    elif stem == "architecture":
        extra = '<script src="/static/js/architecture.js"></script>'
    elif stem == "adlc":
        extra = '<script src="/static/js/adlc.js"></script>'

    html = LAYOUT
    html = html.replace("{{PAGE_TITLE}}", title)
    html = html.replace("{{PAGE_CLASS}}", page_class)
    html = html.replace("{{CONTENT}}", content)
    html = html.replace("{{EXTRA_SCRIPTS}}", extra)

    on_design = stem in DESIGN_STEMS
    html = html.replace("{{NAV_OVERVIEW}}", 'aria-current="page"' if stem == "overview" else "")
    html = html.replace("{{NAV_CONSOLE}}", 'aria-current="page"' if stem == "console" else "")
    html = html.replace("{{NAV_DESIGN}}", 'aria-current="page"' if on_design else "")

    if on_design:
        sub = ['<nav class="design-subnav" aria-label="Agent design sections">']
        for sub_stem, label, href in DESIGN_SUB_LINKS:
            cur = ' aria-current="page"' if sub_stem == stem else ""
            sub.append(f'<a href="{href}"{cur}>{label}</a>')
        sub.append("</nav>")
        html = html.replace("{{DESIGN_SUBNAV}}", "\n".join(sub))
    else:
        html = html.replace("{{DESIGN_SUBNAV}}", "")

    return html.encode("utf-8")