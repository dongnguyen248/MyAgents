# Manual edits — the hunks that are not in `mixed.patch`

Two files only. Both sit inside regions that pre-existing work rewrote, so I could not
reconstruct the "before" side exactly enough to round-trip a hunk. Everything below is the
exact text; apply with your editor, not `git apply`.

---

## 1. `src/asf/api/service/queries.py` (F-06)

Three edits.

### 1a. Import — add one line

In the `from asf.api.service...` import block, directly above
`from asf.api.service.agent_skill_queries import configured_agent_skills`:

```python
from asf.api.service.activity_order import activity_source_id, newest_first
```

Also add, in the `from asf.common...` group:

```python
from asf.common.observer_report import report_observer_failure
```

### 1b. `_activity_events` — report a failing metrics sink

Before (the silent handler):

```python
            except Exception:  # the metrics sink is optional telemetry
                pass
```

After:

```python
            except Exception as error:  # the metrics sink is optional telemetry
                report_observer_failure(logger, site="activity.metrics-events", error=error)
```

If your copy already logs at debug there (`logger.debug(...)`), replace the body with the
`report_observer_failure(...)` line above; the reason for the change is the same (a dead
metrics sink must be visible once, not silently swallowed).

### 1c. `list_activity` — filter events, then order, then build views

Before, the shape was: take `self._activity_events()`, build `_activity_view` for every
event, then filter the *views* and slice the last `limit`. That materialises every run and
every observation before `limit` applies (F-06).

After (this is the version in my tree):

```python
    def list_activity(
        self,
        filter: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Newest first, filters applied before the limit, as it always was.

        Filters run on events now, so only the events that survive the limit
        become response rows — ``_activity_view`` is the expensive half.
        """
        criteria: dict[str, Any] = {**(filter or {}), **kwargs}
        events = list(self._activity_events().values())
        agent_id = criteria.get("agentId")
        if agent_id:
            events = [event for event in events if activity_source_id(event) == agent_id]
        task_ids = self._activity_task_scope(criteria)
        if task_ids is not None:
            events = [event for event in events if event.task_id in task_ids]
        project_id = criteria.get("projectId")
        if project_id:
            events = [event for event in events if event.project_id == project_id]
        ordered = newest_first(events, criteria.get("limit"))
        return [self._activity_view(event) for event in ordered]
```

This body keeps the pre-existing semantics: `agentId` is matched on the *source* id
(`activity_source_id`), `taskId` expands to a split's parts (`_activity_task_scope`), and
`newest_first` is the ordering the feed always had (see
`src/asf/api/service/activity_order.py`, shipped whole in `files/`).

**Ordering guarantee unchanged:** `newest_first(events, limit)` sorts by timestamp and then
truncates, so the result is the same list the old code produced — only the work is smaller.
If your `list_activity` has filters I never saw, keep them and place them in the same
"filter on `events`" loop before `ordered = newest_first(...)`.

Test: `python -m pytest -q tests/unit/test_activity_pagination.py`.

---

## 2. `src/asf/tools/changeset_apply.py` (F-07)

Five edits: one import, one helper, four call sites. The change makes a failing observer
visible at WARNING once per (site, observer, exception type) instead of a debug line nobody
reads.

### 2a. Import

Next to `from asf.tools.changeset import ChangeSet, FileChange`:

```python
from asf.common.observer_report import report_observer_failure
```

### 2b. Helper

Directly above `__all__ = ["apply_changeset", "resolve_within"]`:

```python
def _observer_failed(site: str, error: BaseException) -> None:
    report_observer_failure(logger, site=site, error=error, subject="map-file")
```

(`logger = logging.getLogger(__name__)` already exists in the module.)

### 2c–2f. The four call sites

Each `except` that today swallows a callback error now calls `_observer_failed` with its
own site label. Final state, site by site:

`_make_observer`:

```python
    try:
        return ChangeObserver(callback)
    except Exception as error:
        _observer_failed("changeset.make-observer", error)
        return None
```

`_start_observer`:

```python
    try:
        return observer.start(application, at)
    except Exception as error:
        _observer_failed("changeset.start-observer", error)
        return None
```

`_end_observer`:

```python
    try:
        observer.end(application, preimage, outcome)
    except Exception as error:
        _observer_failed("changeset.end-observer", error)
```

`_reject_observer`:

```python
    try:
        observer.reject(change, type(error).__name__)
    except Exception as observer_error:
        _observer_failed("changeset.reject-observer", observer_error)
```

Only the handler body changes; the `try` targets and the recovery (`return None`, falling
through) are exactly as they were — a broken observer must never fail the change set.

Test: `python -m pytest -q tests/unit/test_observer_failure_surfaces.py`.

---

## Not manual, but worth knowing

- `src/asf/api/service/commands.py` and `src/asf/tools/local.py` **are** in `mixed.patch`,
  yet each has one caveat recorded in `MANIFEST.md` (reconstructed import lines; a duplicated
  `_is_git_repo`). Look at those two hunk sets with your eyes before committing.
- `docs/audit/findings.md` exists on `master` already. Mine is the 14-finding version; merge,
  don't overwrite.
