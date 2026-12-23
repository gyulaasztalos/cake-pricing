"""The intake-only port: cake-order must reach the intake API and nothing else.

Runs a real server on two real sockets, because the split relies on uvicorn
reporting the port a connection was accepted on.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import httpx
import pytest
import uvicorn

from app import serve
from app.config import settings
from app.main import app

INTAKE = "/api/intake/offers"


class Ports(NamedTuple):
    main: str
    intake: str


@pytest.fixture(scope="module")
def ports() -> Iterator[Ports]:
    sockets = [serve.listen(0), serve.listen(0)]
    main_port, intake_port = (s.getsockname()[1] for s in sockets)
    server = uvicorn.Server(uvicorn.Config(serve.split_by_port(app, main_port)))
    thread = threading.Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
        time.sleep(0.02)
    yield Ports(f"http://127.0.0.1:{main_port}", f"http://127.0.0.1:{intake_port}")
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def http() -> Iterator[httpx.Client]:
    with httpx.Client(trust_env=False, timeout=10) as client:
        yield client


@pytest.fixture
def token(monkeypatch) -> dict[str, str]:
    monkeypatch.setattr(settings, "intake_token", "test-intake-token")
    return {"Authorization": "Bearer test-intake-token"}


def _all_routes() -> list[tuple[str, str]]:
    """Every (method, path) the app declares, so a new page is covered by itself."""
    found = [
        (method.upper(), path.replace("{", "").replace("}", ""))
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    ]
    assert ("GET", "/settings/export") in found and ("POST", "/settings/import") in found
    # Not in the schema:
    return [*found, ("GET", "/metrics"), ("GET", "/docs"), ("GET", "/openapi.json")]


def test_main_port_serves_the_whole_app(ports, http, token):
    assert http.get(f"{ports.main}/healthz").status_code == 200
    assert http.get(f"{ports.main}/static/js/offer-form.js").status_code == 200
    # Still answers the intake call too: cake-order moves to the new port later.
    assert http.post(f"{ports.main}{INTAKE}").status_code == 401


def test_intake_port_refuses_every_other_route(ports, http, token):
    reached = []
    for method, path in _all_routes():
        if (method, path) == ("POST", INTAKE):
            continue
        r = http.request(method, f"{ports.intake}{path}", headers=token)
        # The app's own 404s are JSON; a plain-text one was refused before the app.
        if r.status_code != 404 or r.headers["content-type"] != "text/plain; charset=utf-8":
            reached.append((method, path))
    assert reached == []


@pytest.mark.parametrize(
    "path",
    [
        f"{INTAKE}/",
        f"{INTAKE}/../../../settings/import",
        f"{INTAKE}%2F..%2F..%2F..%2Fsettings%2Fimport",
        f"/{INTAKE}",
        "/static/js/offer-form.js",
    ],
)
def test_intake_port_matches_the_path_exactly(ports, http, token, path):
    # raw_path: httpx must not tidy the path up before sending it.
    url = httpx.URL(ports.intake).copy_with(raw_path=path.encode())
    r = http.post(url, headers=token)
    assert r.status_code == 404
    assert r.text == "Not Found"


def test_host_header_cannot_select_the_main_port(ports, http):
    main_host = ports.main.removeprefix("http://")
    r = http.get(f"{ports.intake}/healthz", headers={"Host": main_host})
    assert r.status_code == 404


def test_intake_port_still_needs_the_token(ports, http, token):
    assert http.post(f"{ports.intake}{INTAKE}").status_code == 401
    wrong = {"Authorization": "Bearer wrong"}
    assert http.post(f"{ports.intake}{INTAKE}", headers=wrong).status_code == 401
    assert http.post(f"{ports.intake}{INTAKE}", headers=token, json={}).status_code == 422


def test_intake_port_creates_the_draft(clean_db, ports, http, token):
    payload = {
        "name": "Kovács Éva",
        "email": "eva@example.com",
        "due_date": "2027-03-01",
        "description": "Epres torta",
        "request_date": dt.datetime.now(dt.UTC).isoformat(),
    }
    r = http.post(f"{ports.intake}{INTAKE}", headers=token, json=payload)
    assert r.status_code == 201, r.text
    assert r.json()["offer_id"]


def test_an_unknown_port_is_treated_as_the_intake_port():
    """No server address (a unix socket, another server) must not open the app."""
    from starlette.testclient import TestClient

    client = TestClient(serve.split_by_port(app, 8000), base_url="http://testserver:9999")
    assert client.get("/healthz").status_code == 404


def test_the_image_starts_both_ports():
    dockerfile = (Path(__file__).parent.parent / "Dockerfile").read_text()
    assert 'CMD ["python", "-m", "app.serve"]' in dockerfile
    assert f"EXPOSE {serve.MAIN_PORT} {serve.INTAKE_PORT}" in dockerfile
