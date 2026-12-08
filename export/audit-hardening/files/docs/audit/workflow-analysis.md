# Workflow analysis

Traces were derived by reading the code in this checkout (no runtime execution — see
`verification-report.md` for why). File:line references are the anchors; each step names the
function that implements it.

## W1 — Start a run

```
POST /runs {taskId, projectId, inputs?, context?}            api/app.py:427
  -> FactoryService.start_run(...)                            api/service/commands.py
     -> Orchestrator.start / run_lifecycle.start_execution    run_lifecycle.py:99-112
        _validate_start_inputs        :74-90    blank ids, unknown step ids,
                                                all code steps share one base ref
        run_id = engine._new_id()               uniqueness check against _runs
        _new_execution                :92-118   state = apply(graph, initial, START)
                                                definition + settings snapshot stamped
                                                branch_name = branch_for_run(task, run)
        engine._event(WORKFLOW_STARTED)
        store.transaction(): store.create_execution(run)     mariadb.py:436-452, version=0
```

Invariants worth noting: `definition` and `settings` are snapshotted into the run and later
compared in `engine._load` (`engine.py:184-200`); if the workflow definition or the approval /
code-loop policy changed since the run started, every tick raises
`ValueError("Stored workflow definition or execution policy differs")`. That is a deliberate
refusal to resume a run under different rules, and it is the mechanism `resume_compat.py`
builds on.

## W2 — Drive one step (the dispatch loop)

```
POST /runs/{id}/tick  or  drive loop                      api/app.py:441, :506
  -> Orchestrator.tick(run_id)                            engine.py:364-482
     Phase 1 (short transaction, row locked FOR UPDATE)
       paused?                 -> return the run unchanged
       in_flight set?          -> raise "Interrupted dispatch requires recover()"
       terminal kind?          -> InvalidTransition
       REVIEW kind             -> _sync_approval(run); ai_stage.claim(run) -> token
       otherwise (cooldown ok) -> in_flight = new id; _announce_step_start(run)
     Phase 2 (no transaction held)
       budget_exceeded_message -> fail_or_block_budget(...)      never calls the model
       else -> dispatch_claimed(engine, claimed)
                 _prepare_dispatch -> step, agent_id, execute, request
                 _execute_step_with_hooks -> agent(request)
                 any exception -> _fail(AGENT_EXECUTION_FAILED, ...)
                 _apply_result  -> publish artifacts, route verdicts, next item
     Phase 3 (short transaction)
       stored = _load(run_id)
       _verify_and_sync_claim(stored, claimed, token)   mismatch -> ConcurrentModificationError
       apply_review_result(...); deferred approval request created inside the transaction
       stage changed -> WORKFLOW_STAGE_CHANGED / WORKFLOW_COMPLETED event
       finalize_terminal_run(...); in_flight = None; store.save_execution(claimed)
```

Design strengths (checked): the agent call never runs inside a store transaction; the run is
claimed with a token *and* the row version; a dispatch whose claim was stolen is discarded
rather than written. `_verify_and_sync_claim` also re-attaches `TEST_PROGRESS` heartbeats that
were committed by the progress callback while the dispatch was running (`engine.py:1217-1232`).

Failure paths in this window:

- agent raises → `AGENT_EXECUTION_FAILED` (AGENT failure class), terminal report still sent.
- claim stolen / version bumped by another writer → exception propagates to the caller; the
  run keeps the *other* writer's state. Nothing is silently overwritten.
- approval repository unavailable during Phase 3 → the whole step is rolled back to the
  pre-dispatch snapshot (artifacts, history, state, feedback, retry counter) and the run is
  failed with `INTEGRATION_UNAVAILABLE` (`engine.py:441-470`). Consistent: a step whose
  approval cannot be recorded does not publish anything.

## W3 — Code loop: implement → review → test → fix

```
code_loop.loop_graph(graph, definition, policy)            code_loop.py (StageGraph via state_machine)
  implement --COMPLETE--> review --APPROVE--> test --PASS--> (next task item | full stage | COMPLETE)
                     \--CHANGES_REQUESTED--> fix          \--FAIL--> fix
                                             fix --COMPLETE--> test
test --FAIL (env)       -> ESCALATE (BlockedReason.ENV_FAILURE)      quality_routing.py:126-140
test --FAIL (collection loop, no progress) -> ESCALATE (FIX_NO_PROGRESS)   fix_diagnostics.py:308-337
test --TIMEOUT          -> ESCALATE (TEST_TIMEOUT), fix budget untouched quality_routing.py:153-176
test --NO_TESTS         -> standing skip? apply : ESCALATE (NO_TESTS)     quality_routing.py:181-203
```

Per-item completion (`quality_routing.py:93-102`): when the last task item passes, the runner
checks for a `stage: full` test command set; if one exists it sets `_pendingFullTests` and runs
the whole suite once more before completing the stage. `_route_test_failure` clears that flag
so a failure re-enters the normal fix path.

Stagnation handling (two independent mechanisms, different scopes):

1. **Failure-signature stagnation** — `fix_diagnostics.is_unchanged_test_failure` compares the
   normalized `(exitCode, sorted pytest failure ids)` of the last *N* post-resume reports for
   the current task item. It returns `None` (unknown) whenever the report is truncated or a
   failing command is not pytest, so a non-pytest suite can never trigger it. Combined with
   `is_unrelated_collection_loop` (collection error repeated and the traceback does not touch
   changed files) it escalates as `FIX_NO_PROGRESS` instead of spending more fix budget.
2. **Artifact-review stagnation** — `agents/artifact_review/verdict.py:144-163`
   (`detect_stagnation`) treats a round as progress only if the set of open blocking finding
   ids *shrank*. `merge_findings` keeps ids stable by matching `(category, normalized
   location)` (`verdict.py:103-130`), and unlisted previous findings are carried forward as
   still open. Consequence: a re-reported problem at a *shifted* location gets a new id, so
   `previous_ids <= current_ids` is false and stagnation is not detected for that round; the
   round limit still bounds the loop. Classified as a **potential risk** (MEDIUM confidence),
   not a confirmed defect — I did not run a round sequence to demonstrate it.

## W4 — Escalation and operator decisions

```
ESCALATED (approval gate)     -> approve_anyway        gate_ops.py:59-...   creates an auditable
                                                                             HUMAN/APPROVED decision
                              -> resume (guidance)     gate_ops.deliver_guidance
ESCALATED (test problems)     -> retest / replace_test_commands / skip / cancel
                                 api/app.py:113-222 (escalation routes)
BLOCKED (terminal)            -> orchestrator/blocked.py: transitions to terminal BLOCKED
```

Checked: `approve_anyway` refuses to act unless the current stage kind is `ESCALATED`, the step
`requires_approval`, and the produced artifact exists (`gate_ops.py:59-71`); the override is
recorded as a real approval request + decision (`gate_ops.py:74-...`), so the audit trail is
preserved rather than bypassed.

## W5 — Resume of an interrupted or failed run

```
run.in_flight != None    -> tick refuses; recover() required        engine.py:375-377
recover()                -> clears the claim and re-arms the stage  engine.py:1062-1092
resume_failed()          -> _failed_stage() + resume(reason)        engine.py:1020-1060
resume_compat.validate_resume_compatibility(run, definition)
    -> rejects when a completed step no longer exists / produced types are missing
    -> describe_resume_diffs() reports policy diffs (approval, code loop)   resume_compat.py:67-136
```

Failure/recovery properties:

- A crash *between* Phase 1 and Phase 3 leaves `in_flight` set; the next tick refuses to
  dispatch and demands `recover()`. That converts a silent double-dispatch into an explicit
  operator action — good.
- A crash *inside* Phase 3 rolls back the transaction (claim intact), so the run is re-runnable
  after `recover()`.
- Resuming under a changed workflow definition or policy is refused at `engine._load`, before
  any agent runs.

## W6 — CI gate, merge and terminal reporting

```
test PASS -> ci stage (ci_push_state.py, ci_feedback.py, ci_escalation.py)
          -> merge step (workflow-definitions/software-development.yaml:109)
          -> finalize_terminal_run: COMPLETED / COMPLETED_WITH_WARNINGS / FAILED / BLOCKED
          -> send_terminal_teams_report(...)  once, guarded by run.teams_report_status
```

`send_terminal_teams_report` is called after every dispatch while `teams_report_status is None`
(`engine.py:496-510`), and the status field is the guard against duplicate reporting. The
Teams call is wrapped so an integration failure cannot fail the run — and per F-07 the failure
is only logged.

## State model (for reference)

Stages and triggers come from `src/asf/state_machine/triggers.py`:
`START, COMPLETE, APPROVED, REJECTED, REQUEST_CHANGES, ADVANCE, REVISE, RESUME, ESCALATE,
FAIL, CANCEL, BLOCK, COMPLETE_WITH_WARNINGS, CI_FIX, RETRIGGER`; stage kinds `INITIAL, DRAFT,
REVIEW, REJECTED, APPROVED, ESCALATED, STEP, COMPLETED, COMPLETED_WITH_WARNINGS, FAILED,
CANCELLED, BLOCKED`. The workflow definition
(`workflow-definitions/software-development.yaml`) declares steps `spec, plan, task, implement,
review, test, ci, merge`, which is why the loop stages in `code_loop.py` (`_LOOP_STAGES`,
`FIX_STAGE`, `REWORK_STAGE`) target the three code steps only.
