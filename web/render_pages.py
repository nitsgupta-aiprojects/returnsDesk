"""Assemble HTML pages from layout + content fragments."""
from __future__ import annotations

import json
from pathlib import Path

WEB = Path(__file__).resolve().parent
ROOT = WEB.parent
LAYOUT = (WEB / "templates" / "layout.html").read_text(encoding="utf-8")
PAGES = WEB / "pages"

DESIGN_STEMS = {"process", "architecture", "evals", "harness", "adlc"}

ROUTES: dict[str, tuple[str, str, str]] = {
    "/": ("Overview", "overview-page", "overview"),
    "/console": ("Returns desk", "console-page", "console"),
    "/proof": ("One-page summary", "", "proof"),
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


def _load_summary(path: Path) -> dict:
    if not path.is_file():
        raise RuntimeError(f"Missing eval results file: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if "summary" not in data:
        raise RuntimeError(f"Eval file has no summary key: {path}")
    return data["summary"]


def _category_rows_html(by_category: dict) -> str:
    rows: list[str] = []
    for name, stats in by_category.items():
        if not isinstance(stats, dict):
            raise RuntimeError(f"Invalid category stats for {name!r}")
        label = name.replace("_", " ")
        rate = stats["pass_rate"] * 100.0
        rows.append(
            f"<tr><td>{label}</td><td>{stats['passed']}/{stats['total']}</td>"
            f"<td>{rate:.1f}%</td><td>{stats['avg_rubric']}</td></tr>"
        )
    return "\n".join(rows)


_GOLDEN_SUMMARY = _load_summary(ROOT / "evals" / "results_v1.json")
_HELDOUT_SUMMARY = _load_summary(ROOT / "evals" / "held_out_results.json")

_EVAL_PLACEHOLDERS: dict[str, str] = {
    "GOLDEN_PASSED": str(_GOLDEN_SUMMARY["passed"]),
    "GOLDEN_TOTAL": str(_GOLDEN_SUMMARY["total"]),
    "GOLDEN_VIOLATIONS": str(_GOLDEN_SUMMARY["policy_violations"]),
    "GOLDEN_RUBRIC": str(_GOLDEN_SUMMARY["avg_rubric"]),
    "HELDOUT_PASSED": str(_HELDOUT_SUMMARY["passed"]),
    "HELDOUT_TOTAL": str(_HELDOUT_SUMMARY["total"]),
    "CATEGORY_ROWS": _category_rows_html(_GOLDEN_SUMMARY["by_category"]),
    "EVAL_PASS_LINE": "",
}


def _apply_eval_placeholders(html: str) -> str:
    for key, value in _EVAL_PLACEHOLDERS.items():
        html = html.replace(f"{{{{{key}}}}}", value)
    return html


def legacy_redirect(path: str) -> str | None:
    return LEGACY_REDIRECTS.get(path)


def render(route: str) -> bytes | None:
    if route not in ROUTES:
        return None
    title, page_class, stem = ROUTES[route]
    content_path = PAGES / f"{stem}.html"
    if not content_path.is_file():
        return None
    content = _apply_eval_placeholders(content_path.read_text(encoding="utf-8"))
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