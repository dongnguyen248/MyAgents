"""How the dashboard server binds.

Loopback only, and with the access log off: the two server-sent-event paths
accept the operator token as a query parameter (``EventSource`` cannot send
headers), so an access log would write that token to disk for anyone who can
read the process log.
"""

from __future__ import annotations

from typing import Any

__all__ = ["ACCESS_LOG", "HOST", "server_run_options"]

HOST = "127.0.0.1"
ACCESS_LOG = False
GRACEFUL_SHUTDOWN_SECONDS = 5


def server_run_options(port: int) -> dict[str, Any]:
    """Keyword arguments for ``uvicorn.run``."""
    return {
        "host": HOST,
        "port": port,
        "timeout_graceful_shutdown": GRACEFUL_SHUTDOWN_SECONDS,
        "access_log": ACCESS_LOG,
    }
