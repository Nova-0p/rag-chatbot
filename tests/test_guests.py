"""Guest mode (app/guests.py) and the read-only example reports (app/examples.py)."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import examples, guests
from app.api import research
from app.config import Settings, load_settings
from app.main import create_app


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def send(self, to_email: str, to_name: str, subject: str, html: str) -> bool:
        self.sent.append((to_email, subject, html))
        return True

    def last_code(self) -> str:
        return re.search(r"\b(\d{6})\b", self.sent[-1][1]).group(1)  # type: ignore[union-attr]


class FakeResearch:
    """Just enough of ResearchService for POST /api/research: no model is called."""

    def __init__(self) -> None:
        self.active: set[str] = set()
        self.created: list[str] = []

    def create(self, topic: str, user_id: str | None = None) -> dict[str, Any]:
        self.created.append(topic)
        return {"id": f"{len(self.created):012x}", "topic": topic}


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    base = load_settings()
    return replace(
        base,
        data_dir=tmp_path,
        sessions_dir=tmp_path / "s",
        auth_enabled=True,
        brevo_api_key="",
        guest_mode=True,
        guest_report_limit=2,
        guest_action_limit=2,
    )


@pytest.fixture()
def outbox() -> Outbox:
    return Outbox()


@pytest.fixture()
def client(settings: Settings, outbox: Outbox) -> TestClient:
    app = create_app(settings)
    app.state.auth.mailer = outbox
    return TestClient(app)


def as_guest(client: TestClient) -> None:
    response = client.post("/auth/guest", headers={"Accept": "application/json"})
    assert response.json()["ok"] and response.cookies.get("pilot_session")


def save_report(settings: Settings, report_id: str, user_id: str) -> Path:
    path = settings.research_dir / "reports" / f"{report_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": report_id, "user_id": user_id, "topic": "t", "status": "ready"}))
    return path


def test_one_click_opens_the_workspace_as_a_guest(client: TestClient) -> None:
    as_guest(client)
    home = client.get("/")
    assert "What should we research?" in home.text
    assert "2 of 2 reports left" in home.text
    assert client.get("/api/research", follow_redirects=False).status_code != 401


def test_guest_mode_off_means_no_guests(settings: Settings, outbox: Outbox) -> None:
    client = TestClient(create_app(replace(settings, guest_mode=False)))
    assert client.post("/auth/guest", headers={"Accept": "application/json"}).status_code == 400
    assert "Continue as guest" not in client.get("/auth").text


def test_a_guest_can_start_only_a_few_reports(client: TestClient) -> None:
    fake = FakeResearch()
    client.app.dependency_overrides[research.get_service] = lambda: fake  # type: ignore[attr-defined]
    as_guest(client)
    for topic in ("first topic", "second topic"):
        assert client.post("/api/research", json={"topic": topic}).status_code == 201
    refused = client.post("/api/research", json={"topic": "third topic"})
    assert refused.status_code == 403 and "Create an account" in refused.json()["detail"]
    assert fake.created == ["first topic", "second topic"]


def test_a_guest_has_a_budget_of_model_calls(client: TestClient) -> None:
    as_guest(client)
    session_id = client.post("/api/sessions").json()["id"]
    for _ in range(2):
        assert client.post(f"/api/sessions/{session_id}/messages", json={"content": "hi"}).status_code != 403
    assert client.post(f"/api/sessions/{session_id}/messages", json={"content": "hi"}).status_code == 403


def test_a_guest_cannot_upload_to_the_shared_library(client: TestClient) -> None:
    as_guest(client)
    response = client.post("/api/documents", files={"file": ("a.md", b"# hello")})
    assert response.status_code == 403


def test_signing_up_keeps_the_guest_work(client: TestClient, settings: Settings, outbox: Outbox) -> None:
    as_guest(client)
    session_id = client.post("/api/sessions").json()["id"]
    guest_id = client.app.state.session_store.get(session_id).user_id  # type: ignore[attr-defined]
    path = save_report(settings, "abcdef123456", guest_id)

    assert "move to the account" in client.get("/auth?mode=signup").text
    form = {"email": "k@example.com", "name": "K", "password": "correct horse"}
    done = client.post("/auth/signup", data=form, headers={"Accept": "application/json"}).json()
    user_id = done["next"].split("u=")[1]
    client.post("/auth/verify", data={"u": user_id, "code": outbox.last_code()})

    assert json.loads(path.read_text())["user_id"] == user_id
    assert client.get(f"/api/sessions/{session_id}").status_code == 200
    assert client.app.state.auth.users.by_id(guest_id) is None  # type: ignore[attr-defined]


def test_expired_guests_are_removed_with_their_work(client: TestClient, settings: Settings) -> None:
    as_guest(client)
    session_id = client.post("/api/sessions").json()["id"]
    app = client.app
    guest_id = app.state.session_store.get(session_id).user_id  # type: ignore[attr-defined]
    path = save_report(settings, "abcdef654321", guest_id)
    keep = save_report(settings, "abcdef000000", "someone-else")

    assert guests.purge_expired(app) == 0  # still within its days
    app.state.auth.users.db.execute(  # type: ignore[attr-defined]
        "UPDATE users SET created_at = '2000-01-01 00:00:00' WHERE id = ?", (guest_id,)
    )
    assert guests.purge_expired(app) == 1
    assert not path.exists() and keep.exists()
    assert app.state.auth.users.by_id(guest_id) is None  # type: ignore[attr-defined]
    assert all(s.user_id != guest_id for s in app.state.session_store.list())  # type: ignore[attr-defined]


def test_example_reports_open_without_an_account(client: TestClient, settings: Settings) -> None:
    rows = examples.summaries(settings)
    if not rows:
        pytest.skip("no example reports in examples/reports")
    report_id = rows[0]["id"]
    page = client.get(f"/examples/{report_id}")
    assert page.status_code == 200 and "Example report" in page.text and 'data-readonly="yes"' in page.text
    data = client.get(f"/api/examples/{report_id}").json()
    assert data["status"] == "ready" and data["user_id"] is None and data["numbers"]
    assert client.get(f"/api/examples/{report_id}/export.md").status_code == 200
    assert client.post(f"/api/examples/{report_id}/feedback", json={"text": "x"}).status_code in (401, 404, 405)
    assert client.get(f"/api/research/{report_id}").status_code == 401  # the private copy stays private
    assert rows[0]["topic"] in client.get("/").text  # listed on the welcome page


def test_an_unknown_example_is_a_404(client: TestClient) -> None:
    assert client.get("/examples/000000000000").status_code == 404
    assert client.get("/api/examples/nope").status_code == 404


def test_uptime_monitors_can_check_with_head(client: TestClient) -> None:
    assert client.head("/health").status_code == 200
    assert client.head("/").status_code == 200
