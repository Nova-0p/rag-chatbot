"""Example reports: finished reports shipped with the project that anyone can read, signed in or not.

They live in examples/reports/<id>.json (committed with the code) and are served read-only:

  GET /examples/<id>              the normal report page, without the buttons that change anything
  GET /api/examples/<id>          the report as the page reads it
  GET /api/examples/<id>/export.md

There is no write route, so nothing here can start a model call. To add one, run a report in the app until
it is ready (with its analysis and conflict check), then copy it here:

    uv run python -m app.examples add <report id>      # the id is in the report's URL: /research/<id>
    uv run python -m app.examples list
    uv run python -m app.examples remove <report id>
"""

from __future__ import annotations

import json
import sys
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse, PlainTextResponse

from app.config import Settings, get_settings
from app.research.render import number_sources, report_markdown
from app.research.service import present
from app.research.store import ReportNotFoundError, ReportStore

router = APIRouter(include_in_schema=False)

# Only what the page shows survives the copy: no owner, no chat, no search-index bookkeeping.
PRIVATE_FIELDS = ("user_id", "session_id", "kb", "error")


def store(settings: Settings) -> ReportStore:
    return ReportStore(settings.examples_dir / "reports")


def summaries(settings: Settings) -> list[dict[str, Any]]:
    """The examples for the sidebar and the welcome page, oldest first (the order they were added)."""
    directory = settings.examples_dir / "reports"
    if not directory.is_dir():
        return []
    rows = []
    for report in reversed(store(settings).list()):
        rows.append(
            {
                "id": report["id"],
                "topic": report.get("topic", ""),
                "trust": report.get("trust"),
                "sections": len(report.get("outline", [])),
                "sources": len(number_sources(report)),
            }
        )
    return rows


def load(settings: Settings, report_id: str) -> dict[str, Any]:
    try:
        report = store(settings).get(report_id)
    except ReportNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Example not found") from None
    return present(report)


@router.get("/examples/{report_id}", response_class=HTMLResponse)
def example_page(report_id: str, request: Request) -> HTMLResponse:
    from app.web import shell_for, templates

    report = load(request.app.state.settings, report_id)
    context = {
        **shell_for(request),
        "report_id": report_id,
        "topic": report["topic"],
        "read_only": True,
        "api_base": f"/api/examples/{report_id}",
    }
    return templates.TemplateResponse(request, "research_report.html", context)


@router.get("/api/examples/{report_id}")
def example_report(report_id: str, request: Request) -> dict[str, Any]:
    report = load(request.app.state.settings, report_id)
    report["events"] = []
    report["example"] = True
    return report


@router.get("/api/examples/{report_id}/export.md", response_class=PlainTextResponse)
def example_markdown(report_id: str, request: Request) -> PlainTextResponse:
    report = load(request.app.state.settings, report_id)
    headers = {"Content-Disposition": f'attachment; filename="example-{report_id}.md"'}
    return PlainTextResponse(report_markdown(report), media_type="text/markdown", headers=headers)


# ---------------------------------------------------------------------------------------------- command line
def add(settings: Settings, report_id: str) -> dict[str, Any]:
    """Copy a finished report from the app's data folder into the examples, without its private fields."""
    report = ReportStore(settings.research_dir / "reports").get(report_id)
    if report.get("status") != "ready":
        raise ValueError(f"Report {report_id} is {report.get('status')!r}; only a ready report can be an example.")
    for field in PRIVATE_FIELDS:
        report.pop(field, None)
    report["user_id"] = None
    store(settings).save(report)
    return report


def main(argv: list[str]) -> int:
    settings = get_settings()
    command, *rest = argv or ["list"]
    try:
        if command == "add" and rest:
            for report_id in rest:
                report = add(settings, report_id)
                print(f"added {report_id}: {report['topic']}  ->  /examples/{report_id}")
        elif command == "remove" and rest:
            for report_id in rest:
                store(settings).delete(report_id)
                print(f"removed {report_id}")
        elif command == "list":
            for row in summaries(settings):
                print(json.dumps(row, ensure_ascii=False))
        else:
            print(__doc__)
            return 2
    except (ReportNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
