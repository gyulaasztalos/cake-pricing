"""What keeps the running app safe and observable: the cross-site check, readiness,
the mail timeout, and no database work on the event loop."""

from __future__ import annotations

import importlib
import inspect
import os
import pkgutil

import pytest
from fastapi.testclient import TestClient

from app import routers
from app.main import app

client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
needs_db = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="requires a Postgres DATABASE_URL"
)


# --- writes from other websites --------------------------------------------------
# The Authentik session is a cookie, so a page anywhere on the web could post a form
# here with the chef's rights — including "restore this backup".

FOREIGN = [
    {"Sec-Fetch-Site": "cross-site", "Origin": "https://gonosz.example"},
    {"Sec-Fetch-Site": "same-site", "Origin": "https://masik.pelda.hu"},  # a sibling app
    {"Origin": "https://gonosz.example"},  # an older browser
    {"Origin": "null"},
    {"Origin": "http://testserver.gonosz.example"},
]
OWN = [
    {"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
    {"Sec-Fetch-Site": "same-origin", "Origin": "null"},
    {"Sec-Fetch-Site": "none"},
    {"Origin": "https://testserver"},  # TLS ends at the ingress: the scheme may differ
    {},  # not a browser
]


@needs_db
@pytest.mark.parametrize("headers", FOREIGN)
def test_another_website_cannot_write(clean_db, headers):
    r = client.post("/customers", data={"name": "Betolakodó"}, headers=headers)
    assert r.status_code == 403
    assert "Betolakodó" not in client.get("/customers").text
    assert client.get("/customers", headers=headers).status_code == 200  # links still work


@needs_db
@pytest.mark.parametrize("headers", OWN)
def test_the_app_itself_can(clean_db, headers):
    assert client.post("/customers", data={"name": "Ágnes"}, headers=headers).status_code == 303


@needs_db
@pytest.mark.parametrize("path", ["/api/intake/offers", "/api/purchases/receipts"])
def test_the_token_endpoints_are_not_affected(clean_db, path):
    """They carry no cookie, so there is nothing to borrow; the token decides."""
    r = client.post(path, content=b"", headers=FOREIGN[0])
    assert r.status_code in (401, 503)


# --- readiness --------------------------------------------------------------------


@needs_db
def test_ready_when_the_database_answers():
    r = client.get("/readyz")
    assert (r.status_code, r.json()["status"]) == (200, "ready")


def test_not_ready_without_the_database(monkeypatch):
    from sqlalchemy import create_engine

    from app import main

    nowhere = create_engine("postgresql+psycopg://x:x@127.0.0.1:1/x")
    monkeypatch.setattr(main, "engine", nowhere)
    assert client.get("/readyz").status_code == 503
    assert client.get("/healthz").status_code == 200  # alive: a restart would not help


# --- the rest ---------------------------------------------------------------------


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_the_mail_server_cannot_hang_the_job(monkeypatch, security):
    from email.message import EmailMessage

    from app.services import mailer

    seen: list[object] = []

    def refuse(*_args, **kwargs):
        seen.append(kwargs.get("timeout"))
        raise OSError("down")

    monkeypatch.setattr(mailer.smtplib, "SMTP", refuse)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", refuse)
    monkeypatch.setattr(mailer.settings, "smtp_security", security)
    with pytest.raises(mailer.MailerError):
        mailer._send(EmailMessage())
    assert len(seen) == 1 and isinstance(seen[0], int | float) and 0 < seen[0] <= 60


def test_no_route_does_database_work_on_the_event_loop():
    """An `async def` route runs its (synchronous) queries on the event loop, and every
    other request waits. Read the body in an async dependency instead."""
    # Streams a size-limited body, then hands the import to the threadpool itself.
    allowed = {"import_receipt_api"}
    endpoints = [
        route.endpoint
        for module in pkgutil.iter_modules(routers.__path__)
        if not module.name.startswith("_")
        for route in importlib.import_module(f"app.routers.{module.name}").router.routes
    ]
    assert len(endpoints) > 50
    found = {
        endpoint.__name__
        for endpoint in endpoints
        if inspect.iscoroutinefunction(endpoint)
        and "session" in inspect.signature(endpoint).parameters
    }
    assert found == allowed
