# Task admission queue

Registering many tasks at once is cheap; driving them all at once is not.
Every drive occupies a model gateway slot, a project workspace and an agent,
and `execution.max_concurrent_runs` (default `2`) is the cap that keeps a
burst of tasks from swamping either. A cap implies waiting, and waiting needs
an explicit order — that order is this queue.

## Contract

| Surface | What it shows |
| --- | --- |
| `POST /runs/bulk` | Registers every task in one request (`201` with `{runs, queue}`; `422` when one entry is rejected). Runs beyond capacity come back `QUEUED`. |
| `GET /queue` | `{capacity, active[], queued[], queuedCount}` — who drives now and who waits next. |
| `WorkflowStatus` / task status | `QUEUED` while the run has no slot. The workflow view carries a `queue` block only in that state. |
| Dashboard | Tasks page: "Many tasks at once" (one requirement per line) and a Dispatch queue card. |

## Order

Two lanes, resumed work first:

* `resume` — the run already produced artifacts and needs another drive:
  an approval was decided, a retry came due, an escalation was cleared, or a
  review sent the task back for rework.
* `new` — a freshly registered task.

Within a lane the order is FIFO by the moment the run was *first* queued, so
duplicate pushes (a lost wake-up, an adoption sweep) never cost the run its
place. A run that leaves the queue and comes back later — cancelled and
re-registered — starts again at the tail, like any new arrival.

## Dispatch

`QueueMixin` (same module) owns the admission surface: `start_runs`,
`_drive_in_background` (the entry point every start/decision/resume/retry
uses), `_claim_locked` and the readers behind the views. The claim counts the
active drives and pops the queue head under one condition variable, so two
workers cannot both take the last slot. When a drive ends, `wait_for_drives`,
cancel and every terminal transition notify the pool, which drains the queue in
order — that is the "hand the next task down as soon as an agent is free" part.

A front-of-queue entry only reports `QUEUED` when every slot is taken: with a
free slot a worker claims it within a scheduling tick, and calling that instant
queued would make a run look parked while it is about to move.

Cancelling or pausing never chases the queue: the entry a run leaves behind is
stale, and the pool drops it when it pops it (the drive of a cancelled or paused
run is a no-op, so the next candidate gets the slot). Until then the views keep
reporting the run's own status, and `GET /queue` does not list it as waiting.

A manual `POST /runs/{id}/tick` advances a waiting run one step without taking
it out of the queue: a tick is a nudge, and the run still gets a slot in its own
turn.

## Why review/rework stays fast

The expensive part of a review round-trip is the context already in the run:
artifacts, review history and the fix budget. Sending that run to the back of
a long `new` backlog would idle the agent that has to rework it and delay the
whole chain. Hence `resume` outranks `new`: the rework continues as soon as a
slot frees, and only then do fresh tasks start.

The rate cap is not a new switch: `max_concurrent_runs` already existed, so a
single-task flow behaves exactly as before (a run reports `QUEUED` only when
it genuinely cannot start).
