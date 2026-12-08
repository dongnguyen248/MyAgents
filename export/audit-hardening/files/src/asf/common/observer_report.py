"""Surface a failing observer instead of swallowing it at debug level.

Observability callbacks run on a run's write path: a chart tap, a map observer, a
command notification. If one raises, the run must still finish — but the
operator has to learn that telemetry stopped, otherwise a run completes "green"
with missing audit data and nothing says so.

Logging every failure would flood a long run, so each distinct failure (site +
observer + exception type) is logged once at WARNING and the repeats are only
counted; every ``REPORT_EVERY`` repeats adds one summary line. Nothing but the
site, the observer name, the run id and the exception *type* is logged: an
observer's payload (a file diff, a model reply) must never reach the log.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter

__all__ = ["REPORT_EVERY", "report_observer_failure", "reset_observer_report"]

REPORT_EVERY = 100

_lock = threading.Lock()
_seen: Counter[tuple[str, str, str]] = Counter()


def report_observer_failure(
    logger: logging.Logger,
    *,
    site: str,
    error: BaseException,
    subject: str = "-",
) -> int:
    """Log one WARNING the first time a failure kind appears; return its count.

    ``subject`` names the caller's own scope (a run id, an observer name) and is
    expected to be a short label the caller built from ids, never from payload.
    """
    key = (site, subject, type(error).__name__)
    with _lock:
        _seen[key] += 1
        count = _seen[key]
    if count == 1:
        logger.warning(
            "observer failed: site=%s subject=%s error=%s; "
            "the run continues without that telemetry",
            site,
            subject,
            type(error).__name__,
        )
    elif count % REPORT_EVERY == 0:
        logger.warning(
            "observer still failing: site=%s subject=%s error=%s occurrences=%d",
            site,
            subject,
            type(error).__name__,
            count,
        )
    return count


def reset_observer_report() -> None:
    """Forget the counters (tests only; a process never needs to)."""
    with _lock:
        _seen.clear()
