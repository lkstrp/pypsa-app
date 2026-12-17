# Runs internals

Operators: see [runs.md](../runs.md). This page holds the mechanics behind it.

## Record mounts

The `exec-host` container's `data/projects` mount carries every network record too, since a record is
a directory inside its project's workdir. Under `microvm`, every exec tool call binds those records read-only at `<workdir>/<path>` from the policy's
`readonly_paths` (the mount table is the write policy), so they read a project's networks without
writing to them. Under `unsafe-process` a live run in the workdir makes every call refuse
(`workdir_readonly`).

## Makefile KVM probe

The microvm overlay comes up only on a host with `/dev/kvm`. The Makefile probes
`KVM_GID := $(shell test -e /dev/kvm && stat -c %g /dev/kvm)` (GNU `stat`; empty, hence no
overlay, on any host without the device, including a Mac, where `stat -c` isn't even the right
flag) and adds `-f compose/compose.microvm.yaml` to `COMPOSE`/`COMPOSE_STACK`
whenever it is non-empty. The probe runs only when nothing already set `KVM_GID`, so an env var or
a command-line override wins: `KVM_GID= make dev` forces the base stack even on a KVM host. A
probe result of `0` (the device owned by the host's root group) makes `make dev` and
`make test-stack-up`, the goals that boot a stack, fail: give `/dev/kvm` its
own group, for example with the udev rule `KERNEL=="kvm", GROUP="kvm", MODE="0660"`. Every other
goal, including the render-only `make compose-config` and `make check-compose`, is unaffected.

The Makefile stacks the overlay between the base and the dev file.

Where the overlay is in play, `make dev` and `make test-stack-up`
also depend on `make guest-image`, which calls the build script's own `--check` first so a tarball
already reflecting the current Dockerfile and pinned tool lock isn't rebuilt every time.

## Pixi store details

`VM_PIXI_DIR` is a `runner.exechost.settings.VmSettings` field, and `tools/check_compose.py` is
what `make check-compose` runs.

The first dry run or run of a new lock installs its environment once, in the
install VM, under a `flock` on `envs/<hash>.lock`; concurrent callers for the same lock wait
for that install instead of repeating it. Waiters poll every 2 s and give up after
`VM_INSTALL_TIMEOUT` plus 60 s. The kernel releases the lock when its holder crashes, so a
crashed install never blocks the hash, and the lock file stays in place. Once the environment is
ready the store deletes the project's own `.pixi`.

## Capacity and jobs

`EXEC_HOST_MAX_VMS` (`runner.exechost.settings`, default 4) caps run and call VMs together on the
exec host, through one `VmCap` (`runner/vm/host.py`; VMs carry the label `pypsa-app.kind`
`run` or `call`). The job surface answers 503 at once, which surfaces as `BackendBusyError`,
and the run job's `launch` retries `create` every `Timing.busy_poll_seconds` (10 s), so the run stays
QUEUED.

Every run and every workflow clone is a row in the `jobs` table (`kind` `run` or `clone`), inserted
in the same transaction as the business row. Its `group_key` is `project:<id>`, so one project
has at most one live job: a second run, or a clone, on the same project waits QUEUED instead of
hitting a workdir-busy refusal. A partial unique index on held `group_key`s backs that. A worker
takes a job with `queue.claim_job`, one query on both databases (`FOR UPDATE SKIP LOCKED` on
Postgres, `BEGIN IMMEDIATE` on SQLite) that skips groups already held. The claim sets the kind's
lease (30 s for a turn, 60 s for a run and a clone), and the worker renews held
leases every 10 s (every 2 s for in-loop turns); a worker that stops renewing loses
its jobs to the next claim. Lease writes belong to `backend/jobs/queue.py`. A job child reports its
outcome by exit code (`queue.Outcome`): 0 settled, 1 failed, 3 snooze. The worker applies it with its
own instance id. A failed (or crashed) child frees the claim and sets `run_after` to a backoff of
30 s doubling per attempt up to 10 min, with 10 % jitter; a snoozed child sets `run_after` one lease
length ahead and gets its attempt back. The claim skips a job until its `run_after`, and a publish request
sets `run_after` to now on the open row, claimed or not, waking it; a claim clears it and a
step aside keeps a wake that arrived during the claim. Other enqueues never wake, a second open
row of a kind and ref is refused. A worker polls for work
every second. The commit that enqueues a job also nudges the workers, over the Redis pub/sub
channel `jobs` in server mode and an in-process event in local mode, so the next claim pass starts
at once. The poll is the source of truth and the nudge a hint: a lost nudge costs at most one
interval.

The `jobs` table has eleven kinds, each with a lease and a carrier (a worker child process, or an
in-loop task in the worker itself):

| Kind | Lease | Carrier | Cap |
|---|---|---|---|
| `run` | 60 s | child | `PYPSA_APP_RUNS_WORKER_RUNS` |
| `clone` | 60 s | child | rides under `task` |
| `settle` | 60 s | child | rides under `task` |
| `reconcile` | 60 s | child | rides under `task` |
| `publish` | 60 s | child | rides under `task` |
| `proposal` | 60 s | child | rides under `task` |
| `meter` | 60 s | child | rides under `task` |
| `stop` | 60 s | child | rides under `io` (`PYPSA_APP_RUNS_WORKER_IO`) |
| `turn` | 30 s | in-loop | `PYPSA_APP_RUNS_WORKER_TURNS` |
| `delivery` | 30 s | in-loop | rides under `turn` |
| `callback` | 30 s | in-loop | rides under `io` |

`settle` is a worker child that a terminal `transition()` on a bundle run enqueues; it writes the
verdict columns of the run's `StudyRun` row. `delivery` is an in-loop job beside `turn`, one per session with an
undelivered monitor wake; its body opens one `event` message and queues the reply turn. `stop`
retries a terminal run's backend cancel until the backend confirms it; a route-settled cancel
enqueues it in the transaction of its `transition()`, as the worker's hand-over does. Only
`PYPSA_APP_RUNS_WORKER_KINDS` capacities (`run`, `task`, `turn`, `io`) are configurable; `task`
and `io` are capacities, not job kinds, and the kinds riding under a capacity are claimed whenever
it is. `io` is the lane for short outbound I/O, so a stop never waits behind long `task` children;
a worker claiming `run` or `task` must include it, while a turns-only
worker holds no cluster keys and skips it.

The periodic tick (`worker/tick.py`) runs three phases in order, each isolated so one failure never
skips the next: reap (stale owners, finished jobs), reconcile (stuck runs) and evaluate (settle the
monitors and enqueue a `delivery` job for each session with a pending wake).

A claimed run is alive: the reconcile sweep (`services/runs/reconcile.py`) reads it as such, and only the run
job's own `launch` promotes it to RUNNING.

## Background work

Work that runs outside a request's response takes one of four mechanisms, described in the
`pypsa_app.backend.jobs` package docstring:

- **Durable queue.** A `jobs` row inserted in the business transaction, run as a worker child
  (child kinds) or a worker task through `inloop.drive` (in-loop kinds). Use it for any work that
  must survive a crash or a restart.
- **Nudge.** A wakeup hint for the claim loop. The poll holds the truth.
- **Worker tick and paced phases.** Periodic sweeps, for work that is idempotent and safe to skip
  once.
- **Structural concurrency.** Server loops, heartbeats, listeners and pumps that live as long as
  their owner, and `gather`, `TaskGroup` or `to_thread` inside one request or job.

`tests/structure/test_background_allowlist.py` counts every raw `create_task`, `ensure_future`,
`BackgroundTasks`, `add_task`, `Thread`, `ThreadPoolExecutor` and `run_in_executor` site per
module. A new site needs a deliberate entry, counts only fall, and a site that loses work on a crash
belongs on the queue.

## Run callbacks

A run that settles with a `callback_url` leaves a `callbacks` outbox row, and a `callback`
job on the `io` capacity delivers it. The job POSTs the row's envelope with a 5 s timeout and
follows no redirects:

```json
{"type": "run.settled", "timestamp": "<ISO 8601 settle time>", "data": {"run_id": "...", "status": "..."}}
```

Headers are `webhook-id`, the outbox row id and stable across retries, and `webhook-timestamp`,
the unix seconds of the attempt. Delivery is at-least-once, as a crash between a 2xx and the
`sent_at` stamp resends, so receivers deduplicate on `webhook-id`. There is no signing yet.

A 2xx marks the row sent. A 410 is final and marks it failed with no retry. Every other
status, including 3xx and other 4xx, and every network error fails the attempt and retries
with a backoff of 30 s doubling to a 5 h cap. A 429 or 503 with `Retry-After` (seconds or an
HTTP date) sets the next attempt to that time, clamped to the cap. After 12 retries (13 POSTs,
about 19 h) the row is marked failed, with the last status and an error scrubbed of the URL.
Callback URLs are never logged in clear.

The prune sweep deletes sent rows a day after sending and failed rows 14 days after failing,
never a row whose job is open.

## Snapshot publishing

Seams: `backend/bucket/` (the only boto3 importer; chunk lists, `put_bytes`),
`services/store/{uploads,pointers,index,snapshots}.py` (the store services and the index objects,
whose JSON shapes `index.py` pins and [backends.md](../backends.md#the-bucket-layout) repeats),
`runner/plugin/pypsa_app_snapshot/` (stdlib-only walk, publish and materialise, under the plugins'
standalone-import test) and `services/projects/publish.py` (`HubStore`, the in-process adapter;
`request_publish`; `publish_project`; `ensure_current`).

A publish point calls `request_publish(db, project_id, cause=...)` in its own transaction. That inserts a
`store_publish_requests` row under the project row lock, marks the run unpublished and enqueues a
`publish` job with `wake=True`. The job (`worker/jobs/publish.py`) takes the workdir lock, walks,
publishes version `current + 1` and consumes the requests under the row lock. It exits snoozed
(3) when a run is live on the project and failed (1) on any other error, which backs off without an
attempts cap. Chunked uploads are `request_upload` then `request_parts` then `complete_upload`.
`ensure_current` is the one entry that rebuilds a workdir, before a run or turn and at boot via
`materialise_all`.

The integration stack has a Garage (`compose/garage/`) with a one-shot `garage-init` that drives its
admin API. `tests/integration/test_snapshots.py` covers rebuild after a wipe, a warm no-op run and a
bucket outage (`compose_stop("garage")`, `published: false`, 409 `publish_pending`, then recovery).

The dev Garage's `PYPSA_APP_STORE_BUCKET_*` values live in `compose/dev.env`, not `compose/.env`, so the
production `compose.yaml` still refuses to start without an operator bucket. The Makefile's
`COMPOSE` and `COMPOSE_STACK` pass `--env-file compose/.env --env-file compose/dev.env`; a direct
`docker compose` on the dev or test files needs the same two flags.

## Execution flow

Client → FastAPI → the run job (`worker/jobs/run/`) → `ComputeBackend`. Every run, local or HPC,
is one claimed `run` job. The worker spawns a child process (`python -m pypsa_app.worker.child`)
for it, which loads the run row by id and executes four steps (prepare, launch, monitor,
finalize) over an async `ComputeBackend` protocol (`services/runs/compute/`) whose vocabulary is
runner's own pydantic models. The child runs the job under `asyncio.run`; SIGTERM cancels its task,
which the job turns into `WorkerStopping`. `ComputeAdapter` is the one async adapter over a job surface and a mirror. In server mode the
surface is an `ExecHostClient`, so the run executes on the `exec-host` process (`PUT/GET/POST/DELETE
/jobs/{id}`); in local mode it is an in-process `ShellBackend` over `ProcessTransport`, and a
slurm-ssh backend is a `ShellBackend` over `SlurmSshTransport`. The runner has three transports
(process, microVM, slurm-ssh) under that one `ShellBackend`. The worker child's adapter does the run's calls. The
api builds a fresh adapter per call through `compute.resolve.compute_backend_for(row)` to cancel, delete a run, and
for the stuck sweep.

With a bucket, a slurm-ssh run's wrapper materialises the project's version before Snakemake and
runs the proposal script (propose, then deliver) after it. Finalize and the `proposal` job re-run
that script over SSH. Without a bucket the hub is the courier: `stage` writes the version's rows
as `snapshot.json` and pushes the objects the cluster's tier lacks, and `deliver_proposal` reads
`proposal.json` over SSH, pulls its objects into the hub's tier and returns the document, which
the compute adapter commits in-process and marks with `delivered.json`. Terms: [glossary](../glossary.md).

`ShellBackend` derives a job's status one way: an exit code, then the `cancelled` marker, then a
heartbeat younger than 60 s (running), then `is_alive` (queued), else exited. A job that never wrote
a heartbeat reads as "controller never started". `create` returns queued at once, and `launch`
promotes the row to RUNNING once it returns. The wrapper always writes the heartbeat.

`launch` and `monitor` only observe (the RUNNING move, events, console): `monitor`
tails the backend's console and event streams by byte offset, appending console text to the
app-side log (`services/runs/storage.py`) and projecting events onto `run_jobs` rows
(`services/runs/record.py`). The job computes its ending once, and `finalize` settles the run while
the worker keeps renewing the lease, then writes the job's one terminal status and fires the
callback. A run whose proposal is not yet delivered or pulled is terminal with `published` false,
and the `proposal` job retries it. `finalize` stamps `telemetry_missing` on a job-reported terminal that produced no
events, the app-side backstop for a stream the wrapper contract could not guard.

The event stream is mandatory. The run wrapper probes that the Snakemake logger plugin loads in the
workflow environment before snakemake starts, and a run whose environment cannot load it fails with
that reason instead of running blind. Snakemake 9 is the floor. The stream is a versioned typed
contract that the plugin and the backend share. A header with another schema version stops
telemetry for that run and marks it `telemetry_missing` while the run finishes on its exit code, and
the parser logs and skips a single invalid line. The local backends resolve the environment through
the store before the probe (an install failure ends the run with its own install reason), runs and
dry runs use the store manifest with `--no-install`, slurm-ssh resolves it in the remote env store,
and every `pixi run` in the wrapper is `--no-install`, so nothing after the install step mutates the
environment.

The wrapper ships two plugins into the control dir: the logger plugin in `plugin/` and the
storage plugin `snakemake_storage_plugin_pypsa_app` in `storage-plugin/`
(stdlib plus the Snakemake interface packages). When the
workflow environment already imports a plugin, the wrapper removes its shipped dir and leaves
it off `PYTHONPATH`. It then probes `StorageRegistry.cache_storage_provider`. A Snakemake without
it runs with no output cache, writes no `output-cache/` entry and prints one console line. With
it, the wrapper exports `SNAKEMAKE_OUTPUT_CACHE=pypsa-app://` and passes `--cache`,
`--local-storage-prefix` (a per-job dir under the tier root's `storage/`) and
`--storage-pypsa-app-root`. The tier root is the hub's content store (`VM_STORE_DIR` under
microvm), or `<remote_root>/.cache` on a slurm-ssh cluster. See [backends.md](../backends.md) for the
layout.

The logger plugin attaches failure evidence and the scheduler job id to `job_error`, and the hub
classifies it into the cause taxonomy and stores the class on the job row. A `job_error` without
evidence falls back to hub-side tail scraping.

A cancel request sets `cancel_requested` on the run's open job row, which the run job reads on
every monitor tick and during the busy poll; the UI shows the run as "cancelling" until the job
settles it CANCELLED. A worker that dies mid-run stops renewing, its lease expires, and another
worker claims the job and resumes at `monitor`. The reconcile sweep
(`services/runs/reconcile.py`) is the only reconcile rule left: it fails a QUEUED run older than `PYPSA_APP_RUNS_MAX_QUEUE_AGE` while no live worker serves runs, and
enforces `PYPSA_APP_RUNS_MAX_DURATION` (in local mode the run's own supervisor stops the process at the deadline, then the sweep fails it), writing `status_reason` on the forced
terminal it produces. The worker's tick calls it every `runs.sync_interval`, and its health
(consecutive-failure escalation) lives on `app.state.tick_health`.

Every status change of an existing run row goes through `transition()` in
`services/runs/status.py`, a guarded conditional UPDATE, so exactly one writer wins and fires the
completion callback; a row settled by anyone else is a command the run job obeys by stopping its job.
Only the QUEUED insert in `dispatch.py` writes a status elsewhere.

### VM boundary

`src/runner/vm/` is the microsandbox boundary: only it imports the SDK (`only-runner-vm-imports-microsandbox`).
The exec host starts one `VmHost` per boot, and both consumers (the run transport, the call executor) drive a `Vm`
handle from it, never a `Sandbox`. VM reuse across calls is a consumer change, not a substrate one.
`tests/structure/test_vm_boundary.py` holds the package rule (which modules may name the SDK's handle types) and
`tests/support/fakes/sdk.py` is the one SDK fake.

## Execution tab

The run view's one Execution tab (the former Jobs tab is gone; `section=jobs` falls back to it) is a
depth chart of the run's jobs. It draws from `GET /runs/{id}/jobs` and the pure model in
`features/runs/detail/timeline-model.ts`, the single lane builder (`jobDepths`, `buildRows`,
`rowAggregate`, `producedFiles`).

Each job gets a depth: 0 when nothing upstream of it is a job of the run, else one more than the
deepest job it depends on. One row holds the jobs of one depth, so a row is a stage of the
workflow and its jobs run side by side. Detail comes in three tiers: the chart with its toolbar
and row hover cards, `JobPeek` under the picked bar's row, and `JobSheet` (Summary, Data, Log,
Command), plus a bottom console panel.

State splits two ways. The job id is the URL field `job` of the Execution section. Console mode,
picked row, sheet tab, rule filter and dim-cached live in the section's tab scratch
(`EXECUTION_SCRATCH` in `features/runs/scratch.ts`: `console`, `row`, `sheet`, `rules`,
`dimCached`), which survives a switch to another section and back. `console` `auto` opens the
console for a live run and keeps it closed for a finished one. Overview's "Show job" and "Open
logs" and the Outputs tab's job chip set these fields and switch to the section.

Console lines are tagged server-side. `LineTagger` in `services/runs/logs.py` reads the Snakemake
block grammar, keeps its state across chunk boundaries and tags each line with its job and whether
it belongs to an error block. The console endpoint returns the tagged lines with `format=json`
(`{n, text, job, error}`; the SSE stream emits the same object per line), and `format=text` is
unchanged. There is no per-job endpoint: the client scopes the tagged lines itself (`scopeLines`).
`console_lines(run_id, job=, tail=)` serves the agent's `get_run_status(job=)`.

The Outputs tab is `producedFiles` over the same jobs response, rendered as data cards
(`DataCard`, `useDataFiles`); `useDataFiles` joins each path to its directory listing for the
file's state.

The dependency edges come from the logger plugin. Its `job_info` event carries `input` and
`output` path lists, and `SCHEMA_VERSION` is 2. The `RunJob` row keeps them in the JSON columns
`inputs` and `outputs`. `upstream_ids()` in `services/runs/record.py` derives
`RunJobResponse.upstream` from them by exact path match: a job's upstream is every job whose
`outputs` contains one of its `inputs`. The response carries `upstream` (ids), `upstream_edges`
(`{job, path}`, the id with the joining path), and the job's own `inputs` and `outputs` as
workdir-relative paths.

An event file written under version 1 has no `input`/`output` and is reported as a schema
mismatch, not read as a run without edges.

Compute backends themselves (`compose/backends.yaml`, `slurm-ssh`) are covered in
[backends.md](../backends.md).
