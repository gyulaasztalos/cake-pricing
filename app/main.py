"""Application entrypoint / factory.

Wires static assets, the page routers, and the ops endpoints (/healthz, /readyz,
/metrics). The real UI lives in the routers under app/routers/.
"""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import __version__, metrics
from app.db import engine
from app.i18n import t
from app.routers import (
    calendar,
    components,
    customers,
    documents,
    groups,
    intake,
    inventory,
    offers,
    purchases,
    recipes,
    settings,
    stats,
)

logger = logging.getLogger(__name__)

app = FastAPI(title="cake-pricing", version=__version__)


def _from_another_site(request: Request) -> bool:
    """Whether a browser sent this request on behalf of some OTHER website.

    Sec-Fetch-Site is set by every current browser and cannot be forged by a page;
    a browser without it still sends Origin with a POST. Neither header means it
    is not a browser, so there is no session cookie to abuse. Only the host is
    compared: TLS ends at the ingress, so the scheme seen here differs.
    """
    if site := request.headers.get("sec-fetch-site"):
        return site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    return origin is not None and urlsplit(origin).netloc != request.headers.get("host")


@app.middleware("http")
async def refuse_cross_site_writes(request: Request, call_next):
    """The Authentik session is a cookie the browser attaches by itself, so without
    this any web page the chef visits could post a form here in their name. The
    /api/ endpoints are exempt: they take a bearer token, never the cookie."""
    if (
        request.method not in ("GET", "HEAD", "OPTIONS")
        and not request.url.path.startswith("/api/")
        and _from_another_site(request)
    ):
        logger.warning("refused a cross-site %s %s", request.method, request.url.path)
        return PlainTextResponse(t("errors.cross_site"), status_code=403)
    return await call_next(request)


@app.middleware("http")
async def no_store_dynamic(request: Request, call_next):
    """Dynamic pages must never be cached — otherwise a post-create/edit redirect
    can render a stale list from the browser cache. Static assets (/static) keep
    their default caching."""
    response = await call_next(request)
    if not request.url.path.startswith("/static"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


Instrumentator().instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)
# Custom gauge: last successful price-sync run (read from the DB per scrape).
metrics.register()

STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

for router in (
    offers,
    calendar,
    customers,
    components,
    purchases,
    groups,
    recipes,
    inventory,
    settings,
    stats,
    intake,
    documents,
):
    app.include_router(router.router)


@app.get("/healthz")
def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


@app.get("/readyz")
def readyz() -> JSONResponse:
    """Ready = the database answers; no page works without it. Liveness (/healthz)
    does not ask, because restarting the app would not bring the database back."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.warning("not ready: %s", type(exc).__name__)
        return JSONResponse(
            {"status": "database unavailable", "version": __version__}, status_code=503
        )
    return JSONResponse({"status": "ready", "version": __version__})


@app.get("/")
def index() -> RedirectResponse:
    return RedirectResponse(url="/offers")
