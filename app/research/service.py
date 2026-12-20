"""Runs the research and analysis graphs in the background and keeps the report file up to date."""

from __future__ import annotations

import logging
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any

from langgraph.types import Command

from app.config import Settings
from app.models import utc_now
from app.research import events
from app.research.analysis import AnalysisGraph, report_fingerprint
from app.research.conflict_trust import domain_kind
from app.research.conflict_values import numbers_in
from app.research.conflicts import (
    ConflictGraph,
    after_apply,
    default_choice,
    flat,
    options_for,
    patches_for,
    run_key,
)
from app.research.deps import Deps
from app.research.graph import ResearchGraph
from app.research.kb import remove_report, sync_report
from app.research.reader import domain_of
from app.research.render import number_sources
from app.research.store import ReportStore
from app.research.synthesis import body_basis, is_synthesis
from app.research.usage import UsageTracker

logger = logging.getLogger(__name__)
BUSY = ("planning", "researching", "revising")
CONFLICTS_VERSION = 2  # stored results of older conflict checks are ignored (different shape)
SCOPES = ("all", "section")


def conflict_store(report: dict[str, Any]) -> dict[str, Any]:
    """The report's conflict-check record, with defaults. Off until the user switches it on."""
    stored = report.get("conflicts") or {}
    if stored.get("version") != CONFLICTS_VERSION:
        stored = {}
    scope = stored.get("scope") or {}  # a scope saved before "Custom topic" was removed falls back to "all"
    return {
        "version": CONFLICTS_VERSION,
        "enabled": bool(stored.get("enabled", False)),
        "scope": scope if scope.get("kind") in SCOPES else {"kind": "all", "section_id": ""},
        "key": stored.get("key", ""),
        "checked_at": stored.get("checked_at"),
        "items": stored.get("items", []),
        "cache": stored.get("cache", {}),
        "stats": stored.get("stats", {}),
    }


def stable_labels(items: list[dict[str, Any]], earlier: dict[str, dict[str, Any]]) -> None:
    """A conflict keeps its label (C1, C2 ...) across re-checks, so the one the user just applied does not turn
    into another number; only conflicts found for the first time get new numbers."""
    used: set[str] = set()
    for item in items:
        label = earlier.get(item["conflict_id"], {}).get("label", "")
        item["label"] = label if label and label not in used else ""
        used.add(item["label"])
    number = 1
    for item in items:
        if not item["label"]:
            while f"C{number}" in used:
                number += 1
            item["label"] = f"C{number}"
            used.add(item["label"])


def conflict_view(report: dict[str, Any]) -> dict[str, Any]:
    """What the UI gets: the results, the toggle, whether they are out of date, and the summary counts."""
    record = conflict_store(report)
    live = [item for item in record["items"] if not item.get("dismissed")]
    counts = {
        name: sum(item["resolution"] == name for item in live)
        for name in ("RESOLVED", "RECONCILED", "UNRESOLVED", "ESCALATE")
    }
    per_section: dict[str, int] = {}
    for item in live:
        for sid in item["sections"]:
            per_section[sid] = per_section.get(sid, 0) + 1
    stale = bool(record["checked_at"]) and record["key"] != run_key(report, record["scope"])
    # the choices the user can pick from, each with the sentence it would write and how many it changes
    items = [
        {**item, "recommended": default_choice(item), "options": options_for(report, item)} for item in record["items"]
    ]
    return {
        "enabled": record["enabled"],
        "scope": record["scope"],
        "checked_at": record["checked_at"],
        "stale": stale,
        "items": items,
        "summary": {"total": len(live), "dismissed": len(record["items"]) - len(live), **counts},
        "per_section": per_section,
        "stats": record["stats"],
    }


def present(report: dict[str, Any], running: bool = False, finishing: bool = False) -> dict[str, Any]:
    """A saved report as the page reads it: source numbers, the conflict view, what is out of date.

    `running` / `finishing`: whether this process is still writing it / analysing it. A report saved
    mid-run that is not running here was cut off by a restart (its checkpoint can resume it).
    Also used for the read-only example reports (app/examples.py), which never run."""
    if report["status"] in BUSY and not running:
        report["status"] = "interrupted"
    report["numbers"] = number_sources(report)
    analysis = report.get("analysis") or {}
    report["analysis_stale"] = bool(analysis) and analysis.get("fingerprint") != report_fingerprint(report)
    report["conflicts"] = conflict_view(report)
    basis = body_basis(report["outline"], report["sections"])
    for item in report["outline"]:
        section = report["sections"].get(item["id"])
        if is_synthesis(item) and section:
            section["stale"] = bool(section.get("basis")) and section["basis"] != basis  # body changed since
    report["has_synthesis"] = any(is_synthesis(item) for item in report["outline"])
    report.pop("verification", None)  # saved by an older version (the fact-check tab, now removed)
    post = report.get("post") or {}
    if post.get("state") == "running" and not finishing:
        report["post"] = {**post, "state": "interrupted"}  # the server restarted during the pass
    return report


class ResearchService:
    def __init__(self, settings: Settings, deps: Deps, checkpointer: Any, chunker: Any, vector_store: Any) -> None:
        self.settings = settings
        self.deps = deps
        self.chunker = chunker
        self.vector_store = vector_store
        self.store = ReportStore(settings.research_dir / "reports")
        self.graph = ResearchGraph(deps).build(checkpointer)
        self.analysis_graph = AnalysisGraph(deps).build()
        self.conflict_graph = ConflictGraph(deps).build()
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.active: set[str] = set()
        self.finishing: set[str] = set()  # reports whose analysis pass is running in this process

    # ------------------------------------------------------------------ reading
    def get(self, report_id: str) -> dict[str, Any]:
        report = self.store.get(report_id)
        live = report_id in self.active
        return present(report, running=live, finishing=live or report_id in self.finishing)

    def summaries(self, user_id: str | None = None) -> list[dict[str, Any]]:
        keys = ("id", "topic", "status", "created_at", "updated_at", "trust")
        rows = []
        for report in self.store.list():
            if user_id is not None and report.get("user_id") not in (None, user_id):
                continue
            row = {key: report.get(key) for key in keys}
            row["sections"] = len(report.get("outline", []))
            row["sources"] = len(number_sources(report))
            rows.append(row)
        return rows

    # ------------------------------------------------------------------ actions
    def create(self, topic: str, user_id: str | None = None) -> dict[str, Any]:
        report_id = uuid.uuid4().hex[:12]
        report: dict[str, Any] = {
            "id": report_id,
            "user_id": user_id,
            "topic": topic.strip(),
            "status": "planning",
            "error": "",
            "outline": [],
            "sections": {},
            "sources": {},
            "history": [],
            "runs": [],
            "analysis": None,
            "kb": None,
            "session_id": None,
            "created_at": utc_now(),
            "updated_at": utc_now(),
        }
        self.store.save(report)
        self._submit(report_id, {"report_id": report_id, "topic": report["topic"]}, "plan")
        return report

    def approve_outline(self, report_id: str, outline: list[dict[str, Any]]) -> None:
        self._expect(report_id, "awaiting_outline")
        self.store.update(report_id, status="researching")
        self._submit(report_id, Command(resume={"outline": outline}), "research")

    def revise(self, report_id: str, text: str, section_id: str = "", action: str = "") -> None:
        self._expect(report_id, "ready")
        self.store.update(report_id, status="revising")
        answer = {"text": text, "section_id": section_id, "action": action}
        self._submit(report_id, Command(resume=answer), "revision")

    def recover(self, report_id: str) -> None:
        """Continue a run that died with the server. LangGraph picks up from the last checkpoint."""
        self._expect(report_id, "interrupted")
        self.store.update(report_id, status="researching")
        self._submit(report_id, None, "recovery")

    def delete(self, report_id: str) -> None:
        self.store.delete(report_id)
        events.clear(report_id)
        if self.vector_store is not None:
            remove_report(report_id, self.vector_store)

    def analyze(self, report_id: str) -> dict[str, Any]:
        report = self._expect(report_id, "ready")
        tracker = UsageTracker()
        started = time.time()
        config = {
            "callbacks": [tracker],
            "run_name": "analysis",
            "tags": ["researchpilot", "analysis"],
            "metadata": {"report_id": report_id},
        }
        result = self.analysis_graph.invoke({"report": report}, config=config)
        run = {"kind": "analysis", "at": utc_now(), "seconds": round(time.time() - started, 1), **tracker.summary()}
        self._record(report_id, run, analysis=result["analysis"])
        return self.get(report_id)

    def finish(self, report_id: str) -> None:
        """After a new report: analyse it. Runs in the background; the report is already usable, and a
        failure here is recorded without touching the report."""
        self.finishing.add(report_id)
        try:
            self.store.update(report_id, post={"state": "running", "step": "analysing", "at": utc_now()})
            self.analyze(report_id)
            self.store.update(report_id, post={"state": "done", "step": "", "at": utc_now()})
        except Exception as exc:
            logger.exception("Finishing steps failed for %s", report_id)
            self.store.update(report_id, post={"state": "failed", "step": "", "error": f"{exc}"[:300], "at": utc_now()})
        finally:
            self.finishing.discard(report_id)

    def _record(self, report_id: str, run: dict[str, Any], **fields: Any) -> None:
        """Save a result and append its run to Activity, against the newest copy of the report."""
        with self.store.lock:
            fresh = self.store.get(report_id)
            self.store.update(report_id, runs=[*fresh["runs"], run], **fields)

    def sync_kb(self, report_id: str) -> dict[str, Any]:
        report = self._expect(report_id, "ready")
        if self.vector_store is None or self.chunker is None:
            raise RuntimeError("The vector store is not available")
        result = sync_report(report, self.chunker, self.deps.embedder, self.vector_store)
        return self.store.update(report_id, kb={**result, "synced_at": utc_now()})

    # ------------------------------------------------------------------ conflict check
    def conflicts(self, report_id: str) -> dict[str, Any]:
        return conflict_view(self.store.get(report_id))

    def set_conflicts_enabled(self, report_id: str, enabled: bool) -> dict[str, Any]:
        """Only saves the switch. Switching off makes no LLM call and leaves the report text untouched."""
        with self.store.lock:
            report = self.store.get(report_id)
            record = conflict_store(report)
            record["enabled"] = enabled
            report = self.store.update(report_id, conflicts=record)
        return conflict_view(report)

    def run_conflicts(self, report_id: str, scope: dict[str, str], force: bool = False) -> dict[str, Any]:
        """Run the conflict check for a scope. Cached: the same report text + the same scope returns the saved
        result without any LLM call, unless `force` (the Re-run button)."""
        self._expect(report_id, "ready")
        report = self.store.get(report_id)  # the stored record (get() swaps in the UI view of conflicts)
        record = conflict_store(report)
        if not record["enabled"]:
            raise ValueError("Conflict detection is off for this report")
        scope = clean_scope(scope, report)
        key = run_key(report, scope)
        if not force and record["checked_at"] and record["key"] == key:
            return conflict_view(report)

        tracker = UsageTracker(self.settings.research_max_llm_calls)
        config = {
            "callbacks": [tracker],
            "run_name": "conflicts",
            "tags": ["researchpilot", "conflicts", f"scope:{scope['kind']}"],
            "metadata": {"report_id": report_id, "scope": scope},
        }
        started = time.time()
        state = {"report": report, "scope": scope, "today": date.today().isoformat(), "cache": record["cache"]}
        result = self.conflict_graph.invoke(state, config=config)
        earlier = {item["conflict_id"]: item for item in record["items"]}
        items = []
        for item in result.get("items", []):
            kept = earlier.get(item["conflict_id"], {})  # a dismissal or found lead survives a re-run
            items.append(
                {
                    **item,
                    "dismissed": kept.get("dismissed", False),
                    "applied_at": kept.get("applied_at"),
                    "applied_choice": kept.get("applied_choice"),
                    "leads": kept.get("leads", []),
                }
            )
        # An applied conflict is usually not found again (the report now states one value), but the user may
        # still want to switch to another source: keep it, pointing at the sentences the fix wrote.
        found = {item["conflict_id"] for item in items}
        items += [item for item in record["items"] if item.get("applied_at") and item["conflict_id"] not in found]
        stable_labels(items, earlier)
        stats = result.get("stats", {})
        run = {
            "kind": "conflicts",
            "at": utc_now(),
            "seconds": round(time.time() - started, 1),
            "search_calls": 0,
            "pages_read": 0,
            "scope": scope["kind"],
            "found": len(items),
            **tracker.summary(),
        }
        with self.store.lock:
            fresh = self.store.get(report_id)
            record = conflict_store(fresh)
            record.update(
                scope=scope,
                key=key,
                checked_at=utc_now(),
                items=items,
                cache=result.get("cache", {}),
                stats={**stats, "llm_calls": run["llm_calls"], "seconds": run["seconds"]},
            )
            fresh = self.store.update(report_id, conflicts=record, runs=[*fresh["runs"], run])
        return conflict_view(fresh)

    def _conflict(self, report: dict[str, Any], conflict_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        record = conflict_store(report)
        item = next((i for i in record["items"] if i["conflict_id"] == conflict_id), None)
        if item is None:
            raise ConflictNotFoundError(conflict_id)
        return record, item

    def dismiss_conflict(self, report_id: str, conflict_id: str, dismissed: bool = True) -> dict[str, Any]:
        with self.store.lock:
            report = self.store.get(report_id)
            record, item = self._conflict(report, conflict_id)
            item["dismissed"] = dismissed
            report = self.store.update(report_id, conflicts=record)
        return conflict_view(report)

    def apply_conflict(self, report_id: str, conflict_id: str, choice: str | None = None) -> dict[str, Any]:
        """Rewrite only the sentences the conflict is about, using the source the user picked (`choice`: a
        side's claim id, or "both"; default: the recommended pick). Runs through the normal revision path: the
        graph's feedback step, then the section worker in "patch" mode. Each touched section gets a new version
        and the change shows in Activity like any other revision."""
        self._expect(report_id, "ready")
        report = self.store.get(report_id)
        record, item = self._conflict(report, conflict_id)
        choice = choice or default_choice(item)
        patches = patches_for(report, item, choice)
        picked = next((p for p in item["positions"] if p["claim_id"] == choice), None)
        keep = "all" if len(item["positions"]) > 2 else "both"
        using = f" using {picked['domain']}" if picked else f" keeping {keep} values"
        with self.store.lock:
            fresh = self.store.get(report_id)
            record, item = self._conflict(fresh, conflict_id)
            item.update(after_apply(item, patches), applied_at=utc_now(), applied_choice=choice)
            self.store.update(report_id, conflicts=record, status="revising")
        answer = {
            "text": f"Apply conflict {item['label']}{using}: {item['topic']}",
            "action": "patch",
            "patches": patches,
        }
        self._submit(report_id, Command(resume=answer), "conflict_fix")
        return {"status": "revising", "sections": sorted({p["section_id"] for p in patches})}

    def find_primary_source(self, report_id: str, conflict_id: str) -> dict[str, Any]:
        """A targeted search for the original data behind a conflict. Results are only suggestions: nothing is
        added to the report. A lead "supports" a side only when its page text contains that side's figure,
        and the quote shown is the page's own sentence."""
        report = self.store.get(report_id)
        _, item = self._conflict(report, conflict_id)
        query = item.get("search_query") or f"{item['topic']} official data"
        started = time.time()
        hits = self.deps.search(query, 8)
        ranked = sorted(hits, key=lambda h: domain_kind(domain_of(h["url"]))[1], reverse=True)[:3]
        leads, pages = [], 0
        for hit in ranked:
            page = self.deps.fetch(hit["url"])
            pages += bool(page)
            kind, authority = domain_kind(domain_of(hit["url"]))
            lead = {
                "url": hit["url"],
                "title": hit.get("title", ""),
                "domain": domain_of(hit["url"]),
                "kind": kind,
                "authority": authority,
                "supports": None,
                "quote": "",
            }
            if page:
                lead.update(evidence_in(page["text"], item["positions"]))
            leads.append(lead)
        run = {
            "kind": "conflict_search",
            "at": utc_now(),
            "seconds": round(time.time() - started, 1),
            "search_calls": 1,
            "pages_read": pages,
            "llm_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
        }
        with self.store.lock:
            fresh = self.store.get(report_id)
            record, item = self._conflict(fresh, conflict_id)
            item["leads"] = leads
            item["searched_at"] = utc_now()
            fresh = self.store.update(report_id, conflicts=record, runs=[*fresh["runs"], run])
        return conflict_view(fresh)

    # ------------------------------------------------------------------ internals
    def _expect(self, report_id: str, status: str) -> dict[str, Any]:
        report = self.get(report_id)
        if report["status"] != status:
            raise ValueError(f"Report is {report['status']}, expected {status}")
        return report

    def _config(self, report_id: str, kind: str, tracker: UsageTracker) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": f"research-{report_id}"},
            "callbacks": [tracker],
            "max_concurrency": self.settings.research_parallel_sections,
            "recursion_limit": 60,
            "run_name": f"research_{kind}",
            "tags": ["researchpilot", kind],
            "metadata": {"report_id": report_id, "verify": self.settings.research_verify},
        }

    def _submit(self, report_id: str, graph_input: Any, kind: str) -> None:
        self.active.add(report_id)
        self.pool.submit(self.run, report_id, graph_input, kind)

    def run(self, report_id: str, graph_input: Any, kind: str) -> None:
        """One pass of the graph, until it finishes or stops at a human step."""
        tracker = UsageTracker(self.settings.research_max_llm_calls)
        config = self._config(report_id, kind, tracker)
        started = time.time()
        error = ""
        try:
            for update in self.graph.stream(graph_input, config=config, stream_mode="updates"):
                if kind != "plan":  # a planned outline is shown once the run stops for its review
                    self._save_progress(report_id, update)
        except Exception as exc:
            logger.exception("Research run failed for %s", report_id)
            error = f"{type(exc).__name__}: {exc}"[:400]
            events.emit(report_id, "error", error)
        finally:
            self.active.discard(report_id)
        self._save_snapshot(report_id, config, kind, tracker, time.time() - started, error)

    def _save_progress(self, report_id: str, update: dict[str, Any]) -> None:
        """Show work as it lands: the approved outline at once and each section as soon as it is written,
        not everything when the run ends. `_save_snapshot` still writes the complete state at the end."""
        with self.store.lock:
            report = self.store.get(report_id)
            fields: dict[str, Any] = {}
            for output in update.values():
                if not isinstance(output, dict):  # an interrupt, not a node's output
                    continue
                if "outline" in output:
                    fields["outline"] = output["outline"]
                for key in ("sections", "sources"):
                    if output.get(key):
                        fields[key] = {**report[key], **fields.get(key, {}), **output[key]}
            if fields:
                self.store.update(report_id, **fields, updated_at=utc_now())

    def _save_snapshot(
        self, report_id: str, config: dict[str, Any], kind: str, tracker: UsageTracker, seconds: float, error: str
    ) -> None:
        snapshot = self.graph.get_state(config)
        state = snapshot.values
        waiting = [i.value.get("kind") for task in snapshot.tasks for i in task.interrupts if isinstance(i.value, dict)]

        report = self.store.get(report_id)
        outline = state.get("outline", [])
        ids = [item["id"] for item in outline]
        sections = {sid: s for sid, s in state.get("sections", {}).items() if sid in ids}
        used = {sid for s in sections.values() for sid in s["source_ids"]}
        scores = [s["trust"] for s in sections.values() if s["text"]]

        if error:
            status = "failed" if not sections else "ready"
        elif state.get("blocked"):
            status, error = "blocked", state["blocked"]
        elif "outline" in waiting:
            status = "awaiting_outline"
        elif "feedback" in waiting:
            status = "ready"
        else:
            status = "interrupted"

        # Work done by this run = the stats of the sections named in the newest history entry.
        history = state.get("history", [])
        changed = history[-1]["changed"] if history and kind != "plan" else []
        stats = [sections[c["id"]]["stats"] for c in changed if c["id"] in sections]
        run = {
            "kind": kind,
            "at": utc_now(),
            "seconds": round(seconds, 1),
            "search_calls": sum(s.get("search_calls", 0) for s in stats),
            "pages_read": sum(s.get("pages", 0) for s in stats),
            "sections_run": len(stats),
            **tracker.summary(),
        }
        report.update(
            topic=state.get("topic", report["topic"]),
            status=status,
            error=error,
            outline=outline,
            sections=sections,
            sources={sid: s for sid, s in state.get("sources", {}).items() if sid in used},
            history=state.get("history", []),
            runs=[*report["runs"], run],
            trust=round(sum(scores) / len(scores), 2) if scores else None,
            updated_at=utc_now(),
        )
        self.store.save(report)
        first = kind in ("research", "recovery") and not report.get("analysis") and not report.get("post")
        if status == "ready" and first and self.settings.research_auto_analysis:
            self.store.update(report_id, post={"state": "running", "step": "analysing", "at": utc_now()})
            self.finishing.add(report_id)
            self.pool.submit(self.finish, report_id)
        if status == "ready" and report.get("kb") and self.vector_store is not None:
            try:  # the report is already in the knowledge base: keep it in step with the edit
                result = sync_report(report, self.chunker, self.deps.embedder, self.vector_store)
                self.store.update(report_id, kb={**result, "synced_at": utc_now()})
            except Exception:
                logger.exception("Could not refresh the knowledge base for %s", report_id)


class ConflictNotFoundError(KeyError):
    pass


def clean_scope(scope: dict[str, str], report: dict[str, Any]) -> dict[str, str]:
    kind = scope.get("kind", "all")
    if kind not in SCOPES:
        raise ValueError(f"Unknown scope {kind!r}")
    if kind == "section":
        section_id = scope.get("section_id", "")
        if section_id not in report["sections"]:
            raise ValueError("Pick a section of this report")
        return {"kind": kind, "section_id": section_id}
    return {"kind": "all", "section_id": ""}


def evidence_in(text: str, positions: list[dict[str, Any]]) -> dict[str, Any]:
    """Which side (if any) a fetched page backs: the first sentence of the page that contains every number of
    that side's value. Pure string matching, so the quote is the page's own words."""
    sentences = re.split(r"(?<=[.!?])\s+", flat(text))
    for side in positions:
        wanted = numbers_in(side["value"])
        if not wanted:
            continue
        for sentence in sentences:
            if wanted <= numbers_in(sentence):
                return {"supports": side["claim_id"], "quote": sentence[:400]}
    return {}
