"""Production entrypoint (`python -m app.serve`): one process, two ports.

* ``MAIN_PORT``   — the whole app, for Traefik (behind Authentik) and Prometheus.
* ``INTAKE_PORT`` — ``POST /api/intake/offers`` and nothing else, for cake-order.

The app has no login of its own, so whoever reaches the main port can read the
customers and restore a backup. A NetworkPolicy decides which pods reach which
port, but it cannot tell paths apart; the second port is what lets the
internet-facing cake-order in without handing it everything else.

For development `uvicorn app.main:app --reload` is still enough.
"""

from __future__ import annotations

import logging
import socket

import uvicorn
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.main import app

MAIN_PORT = 8000
INTAKE_PORT = 8001
INTAKE_PATH = "/api/intake/offers"

logger = logging.getLogger("uvicorn.error")


def split_by_port(whole_app: ASGIApp, main_port: int) -> ASGIApp:
    """Serve `whole_app` on `main_port`, and only the intake call on any other port.

    ``scope["server"]`` is the address of the socket that accepted the connection,
    not the Host header, so a client cannot pretend to be on the main port.
    """

    async def dispatch(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            _host, port = scope.get("server") or (None, None)
            is_intake = scope.get("method") == "POST" and scope["path"] == INTAKE_PATH
            if port != main_port and not is_intake:
                await PlainTextResponse("Not Found", status_code=404)(scope, receive, send)
                return
        await whole_app(scope, receive, send)

    return dispatch


def listen(port: int) -> socket.socket:
    """One socket for IPv4 and IPv6 (the cluster is dual-stack)."""
    if socket.has_dualstack_ipv6():
        return socket.create_server(("", port), family=socket.AF_INET6, dualstack_ipv6=True)
    return socket.create_server(("", port))


def main() -> None:
    server = uvicorn.Server(uvicorn.Config(split_by_port(app, MAIN_PORT)))
    sockets = [listen(MAIN_PORT), listen(INTAKE_PORT)]
    # uvicorn announces its address only when it opens the socket itself.
    logger.info("Listening on :%d (whole app) and :%d (intake only)", MAIN_PORT, INTAKE_PORT)
    server.run(sockets=sockets)


if __name__ == "__main__":
    main()
