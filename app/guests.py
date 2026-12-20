"""Guest mode: try ResearchPilot without an account.

With accounts on (AUTH_ENABLED=true) and GUEST_MODE=true, "Continue as guest" makes a throwaway account
(app/auth/service.py `start_guest`) and signs the visitor in. A guest is an ordinary user from then on, so
every page and every ownership check works unchanged, with three differences, all in this file:

  budget   a guest may start GUEST_REPORT_LIMIT reports and make GUEST_ACTION_LIMIT other model calls
           (chat messages, change requests, analysis, conflict checks). Counted in the accounts key-value
           table, so deleting a report does not give the allowance back.
  no docs  a guest cannot upload documents: the document index is shared by every user.
  lifetime after GUEST_TTL_DAYS the login runs out; `purge_expired` then removes the guest's reports,
           chats and memory. Creating an account (or signing in) first moves all of it over (`adopt`).
"""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import HTTPException, Request, status

from app.research.store import ReportNotFoundError, ReportStore
from app.storage.json_store import SessionNotFoundError

logger = logging.getLogger(__name__)

# Model calls that count against a guest's action allowance (POST only).
METERED = re.compile(
    r"^/(?:api|ui)/sessions/[^/]+/messages(?:/stream)?$"
    r"|^/api/research/ask$"
    r"|^/api/research/[^/]+/(?:feedback|analysis|conflicts/run|conflicts/[^/]+/(?:apply|find-source))$"
)
# Closed to guests: the document index is shared by everyone.
SHARED = re.compile(r"^/(?:api|ui)/documents")

SIGN_UP_HINT = "Create an account to keep going. Your reports and chats come with you."


def guest_of(request: Request) -> Any:
    """The signed-in guest, or None for a member, a visitor, or when accounts are off."""
    user = getattr(request.state, "user", None)
    return user if user is not None and getattr(user, "guest", False) else None


def _counter(request: Request, kind: str, user_id: str) -> tuple[Any, str, int]:
    settings = request.app.state.settings
    limit = settings.guest_report_limit if kind == "reports" else settings.guest_action_limit
    return request.app.state.auth.kv, f"guest:{kind}:{user_id}", limit


def used(request: Request, kind: str) -> int:
    guest = guest_of(request)
    if guest is None:
        return 0
    kv, key, _ = _counter(request, kind, guest.id)
    return int(kv.get(key) or 0)


def allowance(request: Request) -> dict[str, int] | None:
    """What the pages show a guest: {"reports_left", "report_limit"}. None for everyone else."""
    if guest_of(request) is None:
        return None
    limit = request.app.state.settings.guest_report_limit
    return {"reports_left": max(0, limit - used(request, "reports")), "report_limit": limit}


def charge(request: Request, kind: str) -> None:
    """Count one report ("reports") or one model call ("actions") for a guest; refuse once the allowance is
    spent. Does nothing for members."""
    guest = guest_of(request)
    if guest is None:
        return
    kv, key, limit = _counter(request, kind, guest.id)
    if int(kv.get(key) or 0) >= limit:
        what = f"Guests can run {limit} reports." if kind == "reports" else "That is the end of the guest allowance."
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"{what} {SIGN_UP_HINT}")
    kv.incr(key, request.app.state.settings.guest_ttl_days * 24 * 3600)


def gate(request: Request) -> str | None:
    """Called by the login middleware for every request. Returns why a guest may not do this, or None."""
    if guest_of(request) is None or request.method not in ("POST", "PUT"):
        return None
    path = request.url.path
    if SHARED.match(path):
        return f"Guests cannot upload documents: the document library is shared. {SIGN_UP_HINT}"
    if METERED.match(path):
        try:
            charge(request, "actions")
        except HTTPException as exc:
            return str(exc.detail)
    return None


# ---------------------------------------------------------------------------------------------- moving and removing
def _reports(app: Any) -> ReportStore:
    components = getattr(app.state, "components", None)
    service = getattr(components, "research", None)
    return service.store if service is not None else ReportStore(app.state.settings.research_dir / "reports")


def adopt(app: Any, guest_id: str, user_id: str) -> int:
    """A guest just signed up or signed in: hand their reports, chats and memory to the account, then drop
    the guest. Returns how many reports moved."""
    moved = 0
    reports = _reports(app)
    for report in reports.list():
        if report.get("user_id") == guest_id:
            reports.update(report["id"], user_id=user_id)
            moved += 1
    store = app.state.session_store
    for session in store.list():
        if session.user_id != guest_id:
            continue
        if session.kind == "home":  # the account has its own research-box conversation
            store.delete(session.id)
        else:
            store.set_owner(session.id, user_id)
    memory = getattr(app.state, "user_memory", None)
    if memory is not None:
        learned = memory.read(guest_id)
        if learned["facts"] or learned["notes"]:
            mine = memory.read(user_id)
            facts = {**learned["facts"], **mine["facts"]}  # what the account already knew wins
            memory.write(user_id, {"facts": facts, "notes": mine["notes"] + learned["notes"]})
        memory.delete(guest_id)
    app.state.auth.remove_user(guest_id)
    logger.info("Guest %s became %s with %d report(s)", guest_id, user_id, moved)
    return moved


def remove_work(app: Any, user_id: str) -> None:
    """Delete everything one (guest) user made: reports with their search index, chats, memory."""
    components = getattr(app.state, "components", None)
    service = getattr(components, "research", None)
    reports = _reports(app)
    for report in reports.list():
        if report.get("user_id") != user_id:
            continue
        try:
            if service is not None:
                service.delete(report["id"])
            else:
                reports.delete(report["id"])
        except ReportNotFoundError:
            pass
    store = app.state.session_store
    for session in store.list():
        if session.user_id == user_id:
            try:
                store.delete(session.id)
            except SessionNotFoundError:
                pass
    memory = getattr(app.state, "user_memory", None)
    if memory is not None:
        memory.delete(user_id)


def purge_expired(app: Any) -> int:
    """Remove guests whose login ran out, with their work. Cheap when there are none; called whenever a new
    guest arrives, so no scheduler is needed. Returns how many were removed."""
    auth = app.state.auth
    gone = 0
    for user_id in auth.expired_guests(app.state.settings.guest_ttl_days):
        try:
            remove_work(app, user_id)
            auth.remove_user(user_id)
            gone += 1
        except Exception:  # one bad file must not stop a new visitor from getting in
            logger.exception("Could not remove expired guest %s", user_id)
    return gone
