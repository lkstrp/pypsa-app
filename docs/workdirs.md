# Project workdirs

A project's workdir *is* the workflow git checkout: repo content at the root, so a rule's
`results/output.txt` lists as `results/output.txt` with no prefix. The app never derives a
project directory from an id.

## Provisioned and registered

Provisioned projects live under `{projects_root}/{project_id}`. Registered projects (local mode,
`Project.path` set) use the user's own directory in place.

The app is a guest in a registered directory. Runs execute the working tree as-is on any backend
the user may use. The app never touches the user's HEAD, branches, index or staging. The app's only
writes are:

- `.pypsa-app/` content;
- the `*.record/` directory it converts next to a network file (and, for an upload, the record in
  the project's `networks/` folder, plus the uploaded or opened source kept beside it as
  `networks/<stem><suffix>`: a hardlink of the app's staged file or a copy of a user's, deliberately
  not git-excluded since it is the project's input and its per-upload name would only accumulate
  exclude lines);
- `katalog/<run>/`, a run attached from the Katalog: read-only links to its networks and records,
  its entry and its config. Snapshots include the folder, git history does not, and a run on a
  cluster does not download it;
- the [run folder](#run-folder) `runs/<run id>/` of each run, which stays when the project is
  deleted;
- the idempotent `.pypsa-app/`, `*.record/`, `/katalog/`, `.script-*` and run folder lines in
  `.git/info/exclude`;
- the [history](#history) on `refs/pypsa-app/projects/<project id>/history`, with the git objects it needs;
- after a run on a remote backend, the files that run created or changed, never over a local edit
  or deletion and never deleting a file. This is the local-mode path (see
  [backends.md](backends.md#without-a-bucket-the-project-folder)). With a bucket configured, a
  cluster run proposes its tree to the hub instead (see
  [backends.md](backends.md#with-a-bucket-configured)).

Delete removes the rows, the `.pypsa-app/` dir inside a registered directory and the project's
refs under `refs/pypsa-app/projects/<project id>/`, nothing else. A ref that cannot be removed
stays, with a warning in the log.
Identity lives in `.pypsa-app/project.json`, so a moved directory reattaches to the same project
row on re-registration.

### Which folders open

Any folder the user can read and write can be a project, except `/`, the home folder and the folders
above it, and the app's data folder with the folders above and inside it. Links are resolved first.
A read-only folder is refused, as the app keeps its files in `.pypsa-app/` inside it. The command
line and the API apply the same rule.

### Folders without git

The app asks three things of a folder separately:

- **Is it there?** Viewing networks, uploads and chat need only this.
- **Does it have git?** A git repository with a commit, at the folder itself. Runs, turn diffs,
  [history](#history), undo and forking a chat need it. A linked worktree counts.
- **Does it have a workflow?** A `Snakefile` or `snakefile` at the root or in `workflow/`.

A [plain folder](glossary.md#plain-folder) lacks git. That includes a subfolder of a repository: no
git command reaches the surrounding repository, and the app says that its root is the place for runs.
The app never runs `git init` and leaves no `.git` entry. A repository without a commit is opened
like a checkout, but stays without runs, diffs, undo and forks until it has one. A repository without an
`origin` is a normal checkout.

The commit and `origin` of a registered directory are read when they are needed, so a commit or
branch switch counts at once. A run keeps the commit it ran, and a turn the one it began with.

### Worktrees

A linked worktree works like any checkout, as a project of its own with its own history ref. All
worktrees of a repository share one `info/exclude`, so the app's lines there apply to each of them.
A fork of a worktree gets a repository of its own with the current branch only. Forking a worktree of
a partial clone that lacks objects is refused: fetch the missing objects first.

### Copies and moves

The app stores the file-system identity of each registered folder.

- A moved or renamed folder keeps its project.
- A copy of a project's folder, made while the original still exists, becomes a new project with a
  new id and its own history ref. The original keeps its chats.
- If the original path no longer holds the project, the folder counts as moved. An original on an
  unmounted drive is therefore taken for a move.
- A folder registered before at the same path opens that project.
- A folder with an id the database does not know, for example after the database was recreated, keeps
  that id.

The data folder must be on a local disk with file locks, and synced or network drives are not
supported for it. They are risky for projects too: a folder's identity can change there, and two
computers can write to it at once.

## Unfilled and filled projects

In server mode a new project whose model has a published template is bound to it and starts
`unfilled`: its workdir holds no source. `GET /api/v1/projects/{id}/workflow` reports the status:

- `unfilled`: bound to a template, nothing filled yet;
- `ready`: the source is on disk;
- `failed`: a fill failed, with the error. The project stays unfilled and the next need retries;
- `absent`: no source on disk, with the reason as the error.

The first need fills the project from the template, once and whole (`ensure_source`). These
fill it:

- a read or file link of a path the template holds;
- any write or upload;
- a dry run, a study check and a run's dispatch.

A read of a path the template lacks does not fill it. Edits made before the fill are kept and
published with it.

A provisioned project with no template has no source and cannot get one: in local mode there
is no template, and in server mode a model without one binds nothing. A write, an upload, a
read of a workflow file, a dry run and a run answer that the project has no source. A study check
reports a failed verdict instead of an error. In local mode, register a checkout of the workflow as a
project to edit or run it. In server mode, create a project for a registered model. A model and its
source are fixed once set.

## History

The app keeps the project's changes as git commits on top of the commit it started from. An
app-owned project has them on its own branch, `pypsa-app/<project slug>` (numbered if that name is
taken), with HEAD on it. A registered directory has them on `refs/pypsa-app/projects/<project id>/history`. That history does
not follow the user's HEAD: each move of it becomes an outside commit, described below.

- **Turn commit.** The files an assistant turn changed or added, except ignored ones, are committed
  when it ends. A turn that starts a run also commits before that run, so it can have more than one
  commit. The author is a fixed assistant identity, with the session, the turn and the user
  (`Requested-by`) as trailers. The subject names the changed file or counts them, never the reply's
  text, as the chat is private to its user.
- **Outside commit.** Changes made outside a turn, such as an upload, an API write or a run writing
  into the project, are committed apart, at the latest before the next turn or run. The author
  is the user who made them, or who ran the run. Where no one is known, it is the user whose action
  committed them, else the app. The subject names the upload, edit or run where known, and a run
  that is still going counts for what changed since it started. A file written through the app after
  a running turn last changed it belongs here, not to the turn, also while a tool call runs.
  In a registered directory, a commit, branch switch, amend or reset by the user also gives an
  outside commit, with the subject `Outside change`, credited to the project's owner, with the new
  HEAD as second parent. It takes what HEAD brought, except files written through the app or by a
  turn that are not committed yet and have not changed since. A file that the user's git command
  rewrote belongs to the outside commit. A commit made while a tool call runs cannot be told apart
  from a branch switch, so what that call wrote and the commit took is left out of the turn's
  changes.
- **Runs.** A dispatch commits pending changes first, then the [run folder](#run-folder) alone,
  authored by the dispatching user with the subject `Run <name>` and a `Run` trailer. A run may
  have waited for a free slot, so pending changes are committed again when its job starts. They are
  committed once more for edits made meanwhile: at the launch for a run in place, during the send
  for a run whose folder is sent to a cluster. The run records the commit it ran, which is the run
  folder's commit or a later one that contains it.
- **Undo.** Undo of the last turn adds a commit that reverts the turn's and restores its files. A
  file changed since is kept, and so is a link that leads out of the project or could together with
  another link. History is never rewritten.

A user commits as `<username>@<instance host>`, never with the account's email, as everyone who can
read the project can download its commits.

A commit holds the tracked files and the new files the workflow's `.gitignore` and
`.git/info/exclude` let through. In a registered directory, files the user's own HEAD tracks count as
tracked, ignored or not. Left out are `.pypsa-app/`, `*.record/`, `.script-*`, untracked
files under `networks/` and `katalog/` and nested repositories. Beyond that, only an undo adds an ignored file, when it
restores one the turn's commit deleted. Files are stored as they are on disk: no content filter, hook or
global git setting applies. A file that is over the upload limit or that the app may not read
refuses the commit, and a run dispatch with it, by name. A turn that edited files names it on its
card. A tracked link that a rebuild from a snapshot could not restore as committed keeps its committed
state until someone changes it.

### Run folder

Every run gets `runs/<run id>/`, written by the app at dispatch:

- `config.yaml` is the config the run reads, byte for byte as it was at dispatch, or the folded
  config of a study run. A run without a config file has none. A missing or unreadable config file
  refuses the dispatch with 422.
- `record.yaml` holds `id`, `name`, `command` (`snakemake` with the run folder's config and the
  run's arguments, without the other flags the app adds), `targets`, `snakemake_args`,
  `config_source` (the config file the run was started with, null for a study's bundle run),
  `image` (the guest image digest, null where none is used or it is unknown) and `inputs`, one line
  per file as `{"path", "size", "sha256"}`, or `{"path", "reason"}` for a file that cannot be
  hashed: `outside_root` (a link leading outside the project), `dangling`, `special` or `invalid`
  (the name).

A change to either file while the run is queued is undone at launch.

The inputs are the files the commit does not hold, hashed from the workdir at dispatch: untracked
files and retrieved files of the snapshot that are not on disk. Left out are
`store.exclude_patterns`, `.pypsa-app/`, `.snakemake/`, `*.record/`, the run folders in `runs/`, the
top-level `logs/`, `benchmarks/` and `katalog/`, and the results folder apart from the run's own.
Result hashes are not recorded. The app keeps the same list with the run
(`GET /api/v1/runs/{id}/inputs`), and it outlives [retention](#eviction-and-retention) until the run
is deleted. With a bucket, the file contents are kept while a study cites the run. Those of other
runs follow normal snapshot retention.

A file over 100 GB that has no cached hash refuses the dispatch with 422. Hashing that takes over
two minutes refuses it with 503 and keeps the hashes it has, so another try goes on from there.

`targets` lists the arguments that are targets for certain: those at the start, after a flag known
to take no value and after `--`. A word after any other flag may be its value, so it is only in
`snakemake_args`.

A workflow whose `.gitignore` ignores `runs/` gets no folder in its commits: the app writes it to
disk, adds nothing by force, and the run records the current commit. A rule that only matches a file
name, such as `config.yaml`, does not keep the app's two files out. The app's own line in
`.git/info/exclude` only keeps the folders out of `git status`, they are committed all the same.

### Download the history

"Download history" in a project's menu gives its commits as one git bundle, for anyone who can read
the project. Run these two commands in a full clone of the model repository:

```
git fetch ~/Downloads/pypsa-app-my-study.bundle pypsa-app/my-study:pypsa-app/my-study
git checkout pypsa-app/my-study
```

The branch then holds every turn and run commit on top of the model's pinned commit, and you can push
it wherever you like. The dialog shows the fetch command with your project's name.

- A later bundle fast-forwards the branch with the same fetch, while you have another branch checked
  out.
- A shallow clone may lack the pinned commit, and the fetch then fails. `git fetch --unshallow` gets
  it.
- The bundle leaves out changes not committed yet, uploaded data and results that git ignores.
- A project without a model gives a full bundle, which can be fetched into an empty repository. So
  does a registered directory whose history does not contain the pinned commit.
- A directory registered from a shallow clone gives a bundle that needs the oldest commits it has.

## Snapshots

The terms used here (store, bucket, snapshot, version) are defined in the [glossary](glossary.md).

In server mode every provisioned project is a versioned snapshot in the bucket, and the workdir is
a cache of it. A snapshot lists each file by path, content hash, size, mtime, mode and whether
git tracks it. It also holds the checkout's commit, tracked symlinks (path and target)
and a git bundle for its history. Content sits in `objects/<sha256>` (see
[backends.md](backends.md#the-bucket-layout)), so equal files cost one copy across versions and
projects. The bundle of a project filled from a template holds only what the project added on top
of the template's pinned commit, and a project that added nothing names the template's bundle. A
restore into a workdir without that commit therefore takes the template's bundle first, then the
project's own. Git state never travels to a run site or back: a site gets the files and tracked
links without a `.git`, and a run's proposal keeps the git state the hub holds. The walk excludes
every `.git` at any depth (the bundle carries the top-level history), `.pixi/`, `.pypsa-app/state`
and the engine directories
`.snakemake/{conda,conda-archive,storage,locks,shadow,iocache,source_cache,auxiliary,singularity}`,
all matched without regard to case. A folder that holds nothing but a nested `.git` is left out too,
unless the snapshot already lists it.

Every publish is a proposal against a `base_version`, and the next version is always the current
one plus 1. A proposal with a stale base is merged into the current snapshot, and one with a base
ahead of the current version is refused with 422. A tree equal to the current snapshot publishes
nothing, so a no-op run and `publish-all` are idempotent.

**Publish points.** A change reaches the snapshot through a publish request, a row in
`store_publish_requests` with a cause: `run` (a run that touched the workdir ended), `turn` (an
assistant turn ended), `upload` (a file or network upload), `write` (a file write, a network
record, a study review or a fill) and `backfill` (`publish-all`). One worker `publish` job per
project consumes the requests under the project row lock, so a change between a walk and the job
marking done is never lost. When the store answers a retried run publish from its earlier result and
later requests are pending, a second publish without the run id follows. With a bucket, a worker
also publishes a project's pending changes before it launches a run, so a run that overwrites an
input leaves the old content in the bucket. A failed publish fails the run. The hub drives the snapshot
library in-process; the HTTP routes under `/api/v1/store/projects/<id>/snapshots`
exist for phase 2 and #790. While a run is queued or running, a session's publish on these routes is
refused with 409 `run_in_progress`; a run token and the hub's own publish are exempt.

**Local mode.** With no bucket there are no snapshots and no versions. Nothing is published or
rebuilt, and the workdir on disk is the only copy of the project. A cluster run sends the folder
and brings back its changes (see
[backends.md](backends.md#without-a-bucket-the-project-folder)).

**Pending.** A change not yet published is pending. `Run.delivery` is `pending` for a run whose
publish is pending, `done` once it is in the snapshot, and `none` for a run with nothing to
deliver, which never blocks. While a project's latest run is pending, creating a new run
answers 409 `delivery_pending`, and the response carries that run's id. Publish never gives up:
it backs off from 30 s doubling to 10 min with no attempts cap, because a bucket outage must never
cost the results of a run that has launched. Only the publish ahead of a launch fails its run, which
has computed nothing yet. It snoozes instead while a run is live on the project, and a new request
wakes a waiting job at once.

**Cluster runs.** With a bucket, a `slurm-ssh` run proposes its own tree. The hub merges the proposal by path
ownership: the run's paths win, every other path keeps the hub's current content. Rows for blobs of
at least `PYPSA_APP_STORE_LAZY_MIN_BYTES` (16 MiB) stay lazy on the hub, and the files API fetches the blob
from the bucket when one is opened. A run whose proposal is not yet delivered has
`Run.delivery` `pending`, blocks a new run on the project like any pending publish, and a
`delivery` worker job retries the delivery with the same backoff.

**Rebuilding.** Before a run or a turn, and at worker boot, a cold or stale workdir is rebuilt
from its snapshot (`ensure_current`): `.git` is restored from the bundle, tracked symlinks are
recreated, git-tracked files, everything under `.snakemake/` and `.pypsa-app/` and
`.snakemake_timestamp` files are copied, since Snakemake rewrites metadata in place and git must
see regular files, and every other file is a link into the tier. A registered directory gets
neither `.git` nor links from the snapshot. A rebuild that was cut off is finished before anything
is committed, and keeps the files edited since. Every blob downloaded from the bucket into the
tier is stamped 2000-01-01T00:00:00Z, whichever reader fetched it, so Snakemake never takes a
fetched input for a changed one. A run on a rebuilt workdir finds its outputs and ends up to date
with zero jobs computed (`RunResponse.work`).

**Backfill.** `pypsa-app manage publish-all` (server mode) publishes every provisioned project's
existing workdir as a `backfill` snapshot, skipping registered projects and projects without a
workdir. Re-running it reports `unchanged`.

**Reindex.** `pypsa-app manage reindex` (server mode) rebuilds cache pointers and snapshot
versions from the bucket's `index/pointers/` and `projects/<id>/snapshots/` objects after a
database reset, and points each project at its newest version. Snapshot versions come back only for projects
whose rows exist with their original IDs, so restore the project rows first; otherwise only cache
pointers return. Restore
[the template rows their git bundles build on](backends.md#the-bucket-layout) with them. An index object without a row is adopted (the index is written before the
commit). Objects of unknown projects and unreadable ones are reported, and so is an index whose
blobs are missing from the bucket, or whose files differ from the ones an evicted name is bound to
(incomplete). Reindex refuses with an error while the collector
holds the `STORE_GC` lock. A version retention dropped is not adopted, since retention deletes its index
object. Re-running it changes nothing.

## Eviction and retention

The tier and the bucket stay bounded by two paced worker phases, which run in a task of their own
beside the tick: the hub site sweep, and retention, the cache cap and the collector, which run in
that order as one phase under the `STORE_GC` lock.

**Hub site sweep** (`PYPSA_APP_STORE_SWEEP_INTERVAL_SECONDS`). Deletes tier objects idle for
`PYPSA_APP_STORE_SITE_IDLE_DAYS`, then the least recently used until the tier fits `PYPSA_APP_STORE_SITE_CAP_BYTES`.
Last use is the later of the object's ctime and its record under `<tier>/uses/`, since object
mtimes are stamped for Snakemake. A record dated ahead of the clock is ignored, since runs can write
the tier. Every other file or symlink in the tier (scratch in `tmp/` and `storage/`, the output
cache's `index/` entries, unknown names) is deleted once its ctime is idle that long and counts
towards the cap. A cached directory in `index/` goes whole, by its newest file. Over the cap, those older than one day go before any object. The per-job storage of
a live job and a `.partial` marker of a running fetch stay. Objects linked from a workdir with a live
run or agent turn, and blobs named by the undelivered `proposal.json` of a live run (unfinished, or its delivery
pending), are kept, as is that run's per-job storage. A proposal of a settled run protects nothing.
The sweep demotes and never drops a
workdir: the links dangle, which is a valid snapshot row, and the app fetches the file from the bucket
when it reads it; a direct open on disk sees a dangling link until then. Without a bucket (local mode) no object is deleted. Pixi environments are removed
when no project's `pixi.lock` hash names them and they are idle. `pixi.toml` and `pixi.lock`
are git-tracked, so the sweep reads them from the hub's workdirs, never from snapshot rows.
Each pass also sweeps the view directories under the store, with or without a bucket: a deleted
project's view goes. The tier, views, envs and backends are separate steps, so one that fails does
not stop the next. A file that cannot be read costs only its own project, as on an execution host
below. The pass is stamped before it runs, so one that fails or is killed still waits out the
interval.
Slurm login nodes run the same rules on their own disks; see
[backends.md](backends.md#eviction-on-the-cluster). An execution host also deletes an idle
workdir with no live run or undelivered proposal after `EXEC_HOST_IDLE_DAYS`, unless its root
carries the hub marker. It then trims its tier, sweeps its view directories (neither in a store
the hub marked) and prunes envs, each as a step of its own, so one that fails does not stop the
next. It has no database, so it honours every undelivered `proposal.json`, and a job counts as live
for its storage while it has no exit file and its control directory changed within the idle limit. A file that cannot be
read costs only its own workdir. A broken proposal or an unlistable run directory keeps what that
workdir links to, and an unreadable lock or manifest leaves its env with only the idle-time
protection.

**Retention** (`PYPSA_APP_STORE_RETENTION_RUNS`, `PYPSA_APP_STORE_RETENTION_DAYS`). Keeps the last K run versions,
every turn, upload, write or backfill version for N days, the current version always and a
pinned version forever. A dropped version loses its row and its bucket index object.

**Collector** (`PYPSA_APP_STORE_GC_INTERVAL_SECONDS`, `PYPSA_APP_STORE_GC_GRACE_SECONDS`). Marks every hash named by
a retained snapshot, a cache pointer, a run's console-log blob, a pending upload and the hashed
inputs of runs a study cites (held until the study or the run is deleted), and deletes
the rest from the bucket once a blob has been unreachable for the grace and its object is older
than the grace. A pending upload row (digest and run) protects its blob while the run is
unpublished or its token is valid, and goes when a commit names the blob. The cache cap
(`PYPSA_APP_STORE_CACHE_CAP_BYTES`) counts each blob once and drops the least recently used pointer
names until the rest fit; a blob's bytes are freed with the last name holding it, and the collector
then deletes it. A pointer whose distinct blobs exceed the cap is refused. An evicted name stays bound
to its files: writing the same files brings the pointer back, other files are refused. A rule whose
output differs on each run is therefore not cached again under an evicted name, it only recomputes.

**Run log.** Every terminal status enqueues an `archive_log` job, held back a minute so the
run's last console lines land first. It drains the rest of the backend's console into the
local `stdout.log`, uploads the file as one blob, records its hash on the run and deletes the
local file. A failed upload, or a backend it cannot reach, fails the job and the worker
retries. Past the runs' log archive window (`log_archive_window`, a day by default) it stops
waiting for the backend. `Run.log_state` records the outcome: `archived`, `partial` when
output is known to be missing, `lost` when a started run kept nothing, `none` when there was
no output, and `local` without a bucket, where the log stays on disk. The run routes read the
local file while it exists and the blob after that, without copying it back to disk.

## Reading files

The api does not serve project files. It lists them and mints links, and a separate file host
serves the bytes (see the [threat model](threat-model.md#project-files)). Every route addresses
a file as a project-relative path at a point in time `at`: empty for the current state, `v<N>` for
a version, `run:<id>` for the version a run produced. A run with no snapshot (live, a pending
proposal, or any run in local mode) is answered from the current files instead, and every listing
says which answered in `source`: `version` or `current`. A redirect reports it in the
`X-File-Source` header.

- `GET /api/v1/projects/{id}/files?path=&at=` lists one directory: name, path, kind, size,
  `media_type` and `digest` per entry, and `stale` with the live `run_id` while a run may still
  change the current files. `media_type` is a guess from the extension and only advisory.
  A `digest` is present when a store link, a fresh walk-state entry or a snapshot row knows it,
  and null otherwise. A listing never hashes and never opens a file. A version or run is listed
  from its snapshot rows.
- `GET /api/v1/projects/{id}/files/{path}?at=&as=` answers 307 to a signed file-host link, with
  `X-File-Source: version|current`. `as` is one of `download`, `inline`, `text` or `zip`; a folder
  uses `zip`. A file that resolves to a stored version carries `Cache-Control: private,
  max-age=<seconds to the end of the current link window>`; a current workdir file is
  `private, no-store`, and so are errors. Errors: 404 missing or `run_version_gone`, 403, 409 for
  a path that is not on the hub during a live run, 503 when the bucket is unreachable.

- `GET /api/v1/projects/{id}/run-file?path=&run_id=` compares the version of one file that a run
  kept with the current file and answers `{kept, differs}`. `kept` is false for a live run
  or one with a pending delivery, in local mode, for a dropped snapshot, for a path not in it and for a blob no
  longer stored, and `differs` is then false too. A missing current file or another size differs,
  except that a file not on the hub during a live run does not, since its content is unknown.
  Equal sizes compare digests, which reads the file when neither a store link nor a fresh
  walk-state entry knows it.

A run's console log (`GET /runs/{id}/logs`) and `networks/export` stay on the api. Uploads under
`workdir/files` are unchanged.

## Network conversion

The app converts each `.nc` network file into a record in a process of its own. The process keeps
only a named list of environment variables, so PyPSA options set through `PYPSA_*` variables do
not apply to a conversion.

Each conversion has two limits:

- Memory: `PYPSA_APP_NETWORKS_CONVERSION_MEMORY_MB`. Unset means 8192 MB or half of the
  machine's memory, whichever is less. A container's own limit is not read, so set the value if
  the app runs under one. Conversions that run at the same time each have this limit. On macOS
  compressed memory is not counted, so a conversion can go somewhat above it.
- Time: 30 minutes.

The network list shows a `failed` entry with the reason. A file that is over a limit, that cannot
be read or converted, or whose process ends unexpectedly fails at the first attempt. It is tried
again only when the file changes, so raising the memory limit alone does not retry it. A failed
upload is not kept: upload the file again.

Other failures can pass on their own, for example a failed disk write or a conversion stopped by
SIGTERM, SIGINT or SIGHUP. These are tried up to three times in all.

## App-owned state

App-owned state lives in a git-excluded `.pypsa-app/` inside the workdir, holding `project.json`,
the config of a study review session and the runner's per-run control files. Dot-prefixed paths never surface through the API. The database holds
every other fact the app coordinates on.

## Charts

Charts are not files: a chart is a [document](glossary.md#document) in the database. Its definition
(source, form, networks or run files, query) binds the networks or the run's files it draws from
and renders live from them, so no drawn result is stored and no `figures/<id>/` bundle exists. A
built-in board figure that nobody adjusted has no document. Charts bound to a run's files are
covered in [runs.md](runs.md#input-charts).
