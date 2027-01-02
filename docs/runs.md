# Runs and runtimes

How workflow runs and assistant tool calls execute, the microVM runtime, and how to start a run
through the API.

## Choose a runtime

The self-host stack ships with code execution off, so nothing runs until you choose a runtime. Set
it in `compose/.env`, then start or recreate the stack with the command shown.

**`disabled`** (shipped). No code runs in the stack. Runs on a backend declared in the
[backends file](backends.md) still work. With none declared, launching a run answers that code
execution is off.

```bash
EXEC_RUNTIME=disabled
```

```bash
docker compose -f compose/compose.yaml up -d
```

**`microvm`**. Confines each run and each tool call to its own microVM. Needs `/dev/kvm` on the host,
in a group other than root's (see [KVM overlay](#kvm-overlay)).

```bash
EXEC_RUNTIME=microvm
```

The overlay also needs `KVM_GID`, the group of `/dev/kvm`. Pass it on the command line, not in
`compose/.env`: the `api` and `worker` load that file, and only the `exec-host` may see the variable.

```bash
KVM_GID=$(stat -c %g /dev/kvm) docker compose -f compose/compose.yaml -f compose/compose.microvm.yaml up -d
```

**`unsafe-process`**. No isolation: users and the assistant can read and change every project's
files. Use it only for people you trust. The `api` logs a warning at start to say so.

```bash
EXEC_RUNTIME=unsafe-process
```

```bash
docker compose -f compose/compose.yaml up -d
```

## Stored settings

Settings changed in the app or with `pypsa-app manage settings set` are stored in the database. A
stored value that is invalid, alone or together with other settings, is left out by itself and the
default applies. Each one is logged as an error, and `/health` answers `degraded` with the setting's
name under `checks.settings`.

The app refuses to start when the value restricts who gets in, what they see, how often they may
ask, whether they pay, which hosts a served page may reach, which paths stay out of the store or how
long a finished run's token, a file link or a presigned bucket URL stays valid, since the default
could allow more than you meant. A change to a running app that would need the same keeps the
settings in force. Two ways fix it:

- set the environment variable named in the error, which overrides the stored value, or
- run `pypsa-app manage settings unset <name>`. The `manage settings` commands start even while the
  app refuses to.

## Runtimes

`EXEC_RUNTIME` (`compose/.env`) is one compose variable, and `compose/compose.yaml` passes it to
three containers under two names: the `exec-host` reads it as `EXEC_RUNTIME`, the `api` and
`worker` as `PYPSA_APP_RUNS_EXEC_RUNTIME`. `/health` compares the api's expectation with the
runtime the exec host reports. The exec host is the one process that executes workflow runs and
assistant tool calls; the `api` and `worker` reach it over HTTP with
`PYPSA_APP_RUNS_EXEC_HOST_SECRET`, which compose fills from the same `EXEC_HOST_SECRET` the
exec host reads. The setting defaults to `disabled` (fail-safe), which `compose/.env` also selects
for the self-host stack. The dev and test stacks load `compose/dev.env` after it, which selects
`unsafe-process`. Local mode pins `unsafe-process` in process, with no exec host.

Under `microvm`, a project's records are mounted read-only into tool calls; under `unsafe-process`,
a live run makes every call refuse.

## Command environment

Runs, tool calls and environment installs do not inherit every variable of the process that starts
them. Names starting with `PYPSA_APP_` or `EXEC_HOST_` and names ending in `_KEY`, `_SECRET`,
`_TOKEN` or `_PASSWORD` are dropped, in any letter case. A licence key named like that therefore
never reaches a command.

For a solver licence under `unsafe-process`, mount the licence file into the `exec-host` and point a
variable such as `GRB_LICENSE_FILE` at it, in a compose override passed with a further `-f`:

```yaml
services:
  exec-host:
    volumes:
    - /opt/gurobi/gurobi.lic:/opt/gurobi/gurobi.lic:ro
    environment:
      GRB_LICENSE_FILE: /opt/gurobi/gurobi.lic
```

A microVM does not see the `exec-host`'s variables or files. Under `microvm`, give run VMs their
variables through `VM_RUN_ENV`, a JSON object, in the same kind of override. Run VMs reach public
addresses only, so a licence server on a private network does not work there:

```yaml
services:
  exec-host:
    environment:
      VM_RUN_ENV: '{"MOSEKLM_LICENSE_FILE": "27000@licence.example.org"}'
```

## KVM overlay

`compose/compose.microvm.yaml` is an opt-in overlay switching the runtime to `microvm`, picked
up only on a host with `/dev/kvm`: `make dev` adds it when the device exists, and `KVM_GID= make dev`
forces the base stack even on a KVM host. A device owned by the host's root group (gid 0) makes
`make dev` refuse to boot: give `/dev/kvm` its own group, for example with the udev rule
`KERNEL=="kvm", GROUP="kvm", MODE="0660"`.

On a KVM host `make dev` boots the local `data-exec/guest-image/guest.tar` guest tarball (the dev overlay's `VM_IMAGE` wins), while the
self-host shape, base plus microvm, pulls `ghcr.io/lukas-develops/pypsa-app-vm:${PYPSA_APP_TAG}`. The
exec-host re-pulls a registry `VM_IMAGE` at every start, so a host following the moving `main`
tag gets the new guest with a restart.

The overlay gives the `exec-host` container, and only it, `/dev/kvm` and its group via
`group_add`; the `api` and `worker` containers get none (the overlay only mirrors the runtime
as `PYPSA_APP_RUNS_EXEC_RUNTIME` into the `api` and `worker`). The microvm runtime opens the device without the container running
as root or gaining capabilities.
The image runs as `appuser` (uid 1000) from its first process, so the bind sources `make dev`
creates (`data/projects`, `data-exec/runner`) must be writable by uid 1000; on a Linux host whose
user has another uid, run `chown -R 1000:1000` on them once (CI does this for its runner).

## Pixi store

The `microvm` runtime keeps one pixi directory, `VM_PIXI_DIR` (plus the optional
`VM_DOWNLOAD_CACHE_DIR`), with two parts: `cache/`, the package cache, and `envs/`,
one installed environment per lock hash. It points the `exec-host` container, the only one that
holds it, at the `runner` named volume (the host-side `data-exec/runner/pixi` bind under `make dev`). `data-exec/` (guest image and
caches) sits beside `data/`, not inside it, because the api and worker mount the `data` volume (plus a `data/projects` bind under `make dev`) and
`make check-compose` rejects any other service that mounts those paths or the `runner` volume.

Only the install VM mounts the pixi directory read-write. Every other VM mounts `envs/`
read-only and no package cache, so a run or an agent tool call cannot change a shared
environment. The first run of a lock installs its environment once and concurrent callers wait
up to `VM_INSTALL_TIMEOUT` plus 60 s. A cold cache measured 48x slower installing a
workflow's conda env than a warm one.

microsandbox keeps no state outside the `exec-host` container (`/home/appuser/.microsandbox`), so
restarting the `exec-host` container ends every run and call VM (an in-container process restart, the
dev `watchfiles` reload, reattaches run VMs); restarting
`worker` ends none. A run VM the exec host cannot reattach is noticed by the
run job's monitor, which fails that run.

## Shared content store

Each run's output cache talks to the shared content store at `pypsa-app://<host>`. A hosted app with a
bucket mints a bearer token per run and passes it through a private (mode 0600) control file, so it
stays out of argv. A local install sets `PYPSA_APP_APP_UPSTREAM_URL` to the URL of a hosted app: its host goes
into the run, reads need no credential and the run has no token, so it never writes pointers or
uploads. With neither, the cache is local only.

A cluster run with thousands of files makes thousands of store calls, so the store routes have a
limit of their own, `PYPSA_APP_INFRA_RATELIMIT_STORE` (default `3000/minute`), and leave the default
limit of the other routes alone. A call with a run token counts per run and a signed-in user's per
user. A download sends no token and counts per address, which the runs of one cluster share.
Publishes, part uploads and pointer writes also count against the
[expensive limit](configuration.md).

The output cache and the step that fetches and sends a cluster run's project files wait and try
again instead of failing:

- A refusal (429) waits as long as the answer names, between 1 and 60 seconds, for up to 10 minutes
  per call.
- A broken connection, a timeout or a status of 500 or above is tried five more times, after 1, 2,
  4, 8 and 16 seconds. An app that stays unreachable turns the output cache off for that Snakemake
  process.
- A missing blob, wrong content, any other 4xx status and an error of the local disk fail at once.

At the end of a run over ssh, sending the results may take 900 seconds, so the run does not look
unfinished for long. What is not sent by then stays `delivery: pending`, and a later try has up to
an hour, of which 55 minutes are for sending. Each try skips the files the store already holds. The
run's console log counts them as `deliver: sent <done>/<total>`.

## Execution

A run reads its config from its [run folder](workdirs.md#run-folder), `runs/<run id>/`, so editing
the picked config file after dispatch changes nothing.

A run's page has an Execution tab and an Outputs tab. Execution is a depth chart of the run's jobs
with three tiers of detail, plus a console.

- **Glance.** One row per stage of the workflow (jobs of the same depth), one bar per job. The
  toolbar filters by rule, dims cached jobs and shows badges; the chart marks failed jobs. Hovering a
  row label shows the rule's jobs, how many were cached or failed, the longest wall time, peak
  memory and the rule count.
- **Peek.** Picking a bar opens a strip under its row with the job's status, rule, wildcards, wall
  time, threads and peak memory, then its input files, an arrow and its output files as cards. A
  failed job adds its error line. Details opens the sheet.
- **Inspect.** The job sheet slides in from the right with Summary (the job's facts and the folded
  traceback), Data (the same file cards), Log (the job's lines, Copy and a link to the log file)
  and Command (the shell command). The picked job is part of the page URL, so a link opens the
  same sheet target.
- **Console.** The toolbar button shows the line count and opens a bottom panel with the whole
  console, job numbers in the gutter. Picking a row scopes it to that row's jobs. It starts open
  while the run is live and closed otherwise.

A file card shows a figure slot, the kind, name and size. A file still on the hub shows Fetch,
a download in progress shows its progress, and an output a failed job removed says it was not
produced. Clicking a ready network opens it, and clicking any other ready file opens its file tab.
The tab shows the current file, names the run's jobs that produced and read it, and offers the run's
kept version when that differs.

The Outputs tab lists the files the run produced, meaning outputs no later job consumed, grouped
by stage with the last stage first and networks leading each stage. A job without outputs of its own,
such as `rule all`, does not count as a consumer. Each card carries a "job N" chip that opens that
job's sheet on the Execution tab. The project's full file tree lives on the project, not on the run.

## Bucket and snapshots

Server mode requires the bucket (`PYPSA_APP_STORE_BUCKET_*`) and each project is published to it after
every change, see [workdirs.md](workdirs.md#snapshots). A finished run reports
`delivery: pending` until its changes are in the snapshot, and a new run on that project answers
409 `delivery_pending` until then. In local mode a cluster run stays `delivery: pending` until
its files are back in the project folder, and `files_not_applied` lists those a local change kept
out (see [backends.md](backends.md#without-a-bucket-the-project-folder)). `work` on a run says what it did: `up_to_date` (it succeeded with
no job to execute), `jobs_computed` and `cache_hits`. The compose `projects` and `store` volumes
are a cache of the bucket until #790. The dev and test stacks bring their own Garage.

## Capacity

`EXEC_HOST_MAX_VMS` (default 4) caps run and call VMs together on the exec host. When the cap is
full, a tool call waits up to `EXEC_HOST_BUSY_WAIT` (default 30 s) for a slot and then answers 503,
while a run stays QUEUED and retries every 10 s.

A worker claims only the capacities in `PYPSA_APP_RUNS_WORKER_KINDS` (default `run,task,turn,io`), at most `PYPSA_APP_RUNS_WORKER_RUNS` runs
and `PYPSA_APP_RUNS_WORKER_TASKS` short `task` jobs at once (default 2 each; 0 never claims that kind);
`PYPSA_APP_RUNS_WORKER_TURNS` caps assistant turns and `PYPSA_APP_RUNS_WORKER_IO` (default 8) the
backend stops of cancelled, timed-out, budget-cancelled, crashed and deleted runs and account emails. A worker claiming `run` or `task` must also claim `io`, with `PYPSA_APP_RUNS_WORKER_IO` above 0. A project has at most one
live job: a second run on the same project waits QUEUED.

A queued run has no time limit: it waits until a worker takes it or it is cancelled.

Compute backends themselves (`compose/backends.yaml`, `slurm-ssh`) are covered in
[backends.md](backends.md), and the terms they use (store, site tier, snapshot, proposal) in the
[glossary](glossary.md).

## Input charts

A chart can draw from files in a run's workdir instead of a network: NetCDF, GeoJSON and CSV. It
takes one of three forms:

- **grid**: a NetCDF variable drawn as cells;
- **geometry**: vector features drawn as polygons, points or lines;
- **table**: a CSV or NetCDF file drawn as a cartesian chart.

A chart can carry a window that frames and masks the figure. The window is either a bounding box
(west, south, east, north) or a GeoJSON file, optionally filtered by a feature property.

A file the hub cannot read yet leaves the figure pending, in one of these states:

- **remote**: the file is on a backend and is fetched when the figure is opened;
- **too large**: the file is over the fetch limit and is not brought to the hub;
- **missing**: no such file exists;
- **live**: a run holds the workdir, so the file cannot be read until it ends;
- **filling**: a background fill is bringing the file to the hub.

The run's Inputs board holds these figures. A pending figure re-renders once its file arrives.

## Katalog runs

A [Katalog run](glossary.md#run-katalog) was solved outside the app and has no row among the runs
here. The assistant lists those of the project's model (`find_runs`) and attaches them
(`attach_run`). A study may name one as its reference: its config is folded under the bundle's
changes, so submitting needs the attached entry or a readable index.

## Creating runs via API

Runs are created via `POST /api/v1/runs/` with a JSON body. The `Accept: application/json` header
is required, otherwise the SPA catch-all serves HTML. Every run belongs to a project and executes in
that project's workdir. In server mode dispatch fills an unfilled project from its template, so a new
project of a registered model needs no setup call. In local mode the project must be a registered
folder that is a git repository with a commit and holds a workflow (see
[workdirs](workdirs.md#folders-without-git)). `GET /api/v1/projects/{id}/workflow` reports its status.

Dispatch commits pending changes, writes the [run folder](workdirs.md#run-folder) with the config
and a record of the command, image and data inputs, and commits it, unless the workflow ignores
`runs/`. `GET /api/v1/runs/{id}/inputs?limit=&offset=` returns the input list
(`items`, `total`, `total_size`). The list outlives snapshot retention. The
input files of a run are kept while a study cites it, others follow normal snapshot retention. Key
fields:

- `project_id` (required): UUID of the project the run belongs to
- `configfile`: path to a config file in the workflow repo. A missing or unreadable one is a 422
- `backend_id`: UUID of the compute backend (`GET /api/v1/runs/backends` lists them)

A **validation run** is a normal run using `config/test/config.validator.yaml` as the configfile,
a lightweight pypsa-eur config for quick validation. It is not a special app mode, just a config
choice.

In local mode send the token of the running app as `Authorization: Bearer <token>`. It is in the
file `token` in the data folder (`--data-dir`, by default `~/.local/share/pypsa-app` on Linux and
`~/Library/Application Support/pypsa-app` on macOS), exists while the app runs and changes on every
start. `-H @-` reads the header from stdin, which keeps the token off the command line that other
accounts can read:

```bash
printf 'Authorization: Bearer %s' "$(cat ~/.local/share/pypsa-app/token)" |
  curl -H @- -H "Accept: application/json" http://127.0.0.1:8000/api/v1/projects/
```

In server mode log in through `POST /api/v1/auth/login` and send the session cookie.

```bash
# server mode: log in first
curl -c cookies.txt -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" -d '{"identifier": "...", "password": "..."}'
curl -X POST http://localhost:8000/api/v1/runs/ \
  -H "Accept: application/json" \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{"project_id": "<project-uuid>", "configfile": "config/test/config.validator.yaml", "backend_id": "<backend-uuid>"}'
```
