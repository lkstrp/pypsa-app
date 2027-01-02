# Compute backends

Which clusters a deployment can run workflows on, and how. `PYPSA_APP_RUNS_BACKENDS_FILE` names a YAML
file with a top-level `backends` list; each entry declares one compute backend by `type`.
This page covers the file format, what boot does with it, and the `slurm-ssh` backend in
full. See [docs/authorization.md](authorization.md) for who may pick a given backend once
it exists (the allowlist).

## File location and boot sync

`PYPSA_APP_RUNS_BACKENDS_FILE` (setting `runs.backends_file`) defaults to `backends.yaml` under `app.data_dir` in
either deployment mode. The compose stack sets it explicitly to
`/etc/pypsa-app/backends.yaml`, mounting `compose/backends.yaml` read-only into the `api`
and `worker` containers at that path; local mode has no such override, so it reads
straight out of `data_dir/backends.yaml`. Pointing `PYPSA_APP_RUNS_BACKENDS_FILE` at a path that does not
exist fails boot outright; leaving it unset and having no file at the default location does
not, it just means zero backends configured (server mode with `PYPSA_APP_RUNS_EXEC_RUNTIME=disabled`) or
the local sentinel alone (local mode, or server mode with an `PYPSA_APP_RUNS_EXEC_RUNTIME` configured).

At boot, every parsed entry is upserted into the `compute_backends` table by `name`:
a name that already has a row updates its type and flips `is_active` back on, a new
name inserts an active row, and a row whose name is no longer present in the file is
deactivated (`is_active = False`), never deleted -- a run that still points at it keeps a
display name instead of losing its backend reference. In server mode a new name starts closed to
members, and an admin opens it or lists users under Admin, Backends. A renamed entry counts as a new
name, so it starts closed too: the old row keeps its access settings, which do not carry over, and boot
logs a warning when it retires a row that is restricted or lists users. Local mode always prepends a reserved
sentinel row, the in-process `local` backend, ahead of the file's own entries; server mode
prepends the same sentinel whenever `PYPSA_APP_RUNS_EXEC_RUNTIME` is not `disabled` and
`PYPSA_APP_RUNS_LOCAL_ENABLED` is on, so the `exec-host`
service executes those runs, running the runtime `PYPSA_APP_RUNS_EXEC_RUNTIME` names (`microvm` needs the
exec host's own `/dev/kvm`; `unsafe-process` needs none). Server mode therefore requires
`PYPSA_APP_RUNS_EXEC_HOST_URL` and `PYPSA_APP_RUNS_EXEC_HOST_SECRET` (the same secret the exec host is started with) whenever
`PYPSA_APP_RUNS_EXEC_RUNTIME` is not `disabled`. Server mode never executes a job in the worker itself:
a `local` run without an exec host fails with a reason naming the missing setting. Turning `PYPSA_APP_RUNS_EXEC_RUNTIME` back to `disabled` retires the row the next
time boot syncs, the same deactivation a removed file entry gets, and fails any run still
queued or running on it the same way `PYPSA_APP_RUNS_LOCAL_ENABLED=false` does. A file entry is not
allowed to name itself `local` (`RESERVED_LOCAL_NAME`), and a duplicate name within the file
itself fails to load.

In server mode, `PYPSA_APP_RUNS_LOCAL_ENABLED=false` (setting `runs.local_enabled`, default on) leaves
the sentinel out while `PYPSA_APP_RUNS_EXEC_RUNTIME` stays set: agent tool calls and dry runs keep executing on
the exec host, but every run goes to a backends-file backend. It applies at the next restart,
where the `local` row goes inactive (old runs keep its name, and turning the setting back on
reactivates it) and any run still queued or running on it is failed with a reason naming both
settings. There is no drain, so let local runs finish before flipping it. With the setting off and
no backend declared (no backends file, or an empty `backends` list), runs are disabled: the
interface hides them and a launch is refused with the reason. Runs left on a removed backend are
still failed once they pass their time limit. Local mode ignores the setting.

`unsafe-process` runs workflow code directly inside the `exec-host` container, with that
container's own network position (it holds no database or Redis credentials). It has no
isolation, so it is only for people you trust (see
[Choose a runtime](runs.md#choose-a-runtime)). `microvm` is the production runtime: the workflow
runs in an ephemeral guest with no access to the exec host's environment or network.

The run-files store is the named compose volume `store`, mounted at `/data/store` in the api, worker
and exec host (`PYPSA_APP_STORE_LOCAL_DIR` on the first two, `VM_STORE_DIR` on the exec host). Under `microvm` the
exec host builds hardlink views from it, which needs the store on one filesystem the exec host can
hardlink within, and it refuses to start when `VM_STORE_DIR` is unset or the root fails that check.
`VM_STORE_DIR` is required for every exec host runtime.

## The `slurm-ssh` entry

The terms store, bucket, site tier, snapshot and proposal are defined in the [glossary](glossary.md).

A Slurm cluster reached over SSH by its login node, driven with the system `ssh`/`rsync`
binaries (the `backend` Dockerfile stage installs `openssh-client` and `rsync` for this).

| Field | Required | Description |
|---|---|---|
| `name` | yes | Unique backend name. |
| `type` | yes | `slurm-ssh`. |
| `host` | yes | The ssh target's hostname. A pinned login node, not a round-robin alias: `status` and `cancel` re-derive everything from that same host's own control files and clock on every call, so a different node on a later connection would see a different (or missing) state. |
| `user` | no | The ssh user. Absent, ssh's own config and default known_hosts decide, under `BatchMode`. |
| `key_path` | no | Private key file used to authenticate. Absent, ssh's own config and default known_hosts decide, under `BatchMode`. A leading `~` expands on the app host, alongside `${VAR}`. |
| `known_hosts` | no | A `known_hosts` file the connection is verified against (`StrictHostKeyChecking=yes`); an unknown or mismatched host key refuses the connection rather than prompting or trusting it. The hostname recorded in this file must match `host` exactly, since that is the name ssh looks up in it (for an ssh config alias, its `HostName`, see Local mode). Absent, ssh's own config and default known_hosts decide, under `BatchMode`. A leading `~` expands on the app host, alongside `${VAR}`. |
| `remote_root` | no (default `~/pypsa-app`) | Directory on the login node that holds one mirror per project, named by the project's id, so a moved folder keeps its mirror and two folders never share one. An absolute path writable by the cluster account, or one starting with `~`: `~` is resolved once against the login node's home, and every command the app sends then quotes the resolved path. A relative path fails the file load. |
| `pixi_cache_dir` | no | Package cache for the install job. Absent, `<remote_root>/.cache/pixi`, on the same filesystem as the env store so pixi hardlinks packages into each environment. Override it only when that filesystem misbehaves with pixi's cache file locks. Absolute or `~`-rooted like `remote_root`. |
| `cache_cap_mib` | no (default unbounded) | Cap in MiB on the blobs under `<remote_root>/.cache/objects`, the output cache's content. Above it the z3 sweep deletes the least recently used blobs until the rest fit. A blob linked from a mirror with a live run, or named by an undelivered `proposal.json`, is never deleted, even when that leaves the tier over the cap. |
| `idle_days` | no (default `14`) | Days a blob, a mirror or a pixi environment may go unused before the z3 sweep removes it. The hub's own tier uses `PYPSA_APP_STORE_SITE_IDLE_DAYS`. |
| `snakemake_args` | no (default `[]`) | Extra Snakemake CLI arguments merged with the run's own. Sticky flags (`--set-resources`, `--set-threads`, `--set-scatter`, `--set-resource-scopes`, `--config`) merge per key, the run's value winning; everything else is passed through in order, the backend's ahead of the run's, after `--profile <name>`. The backend never injects `--executor slurm`, `--jobs N` or a partition or account itself; those come from the profile. A destructive or state-faking flag (`--unlock`, `--delete-*-output`, `--cleanup-*`, `--touch`, `--dry-run`, `--directory`) fails the file load; `--profile`, `--workflow-profile`, `--executor`, `--configfile` and `--logger`, which a run request may not carry, stay the backend's to set here. |
| `profile` | no (default `slurm`) | Name of the Snakemake profile on the cluster account, passed to Snakemake as `--profile <name>`. Resolved on the login node as `~/.config/snakemake/<name>` (honouring `XDG_CONFIG_HOME`), then `/etc/xdg/snakemake/<name>`; the first directory holding a `config.v8+.yaml` or `config.yaml` wins, `config.v8+.yaml` first as Snakemake 8 does. A profile shipped in the workflow goes through `snakemake_args: ["--workflow-profile", ...]` instead. See Snakemake profile below. |
| `default` | no (default `false`) | Marks the backend a run lands on when the request names none, on at most one entry. Without it, a run with several non-local backends must name one (see Choosing a backend from chat). |

### `${VAR}` environment references

`host`, `user`, `key_path`, `known_hosts`, `remote_root`, `pixi_cache_dir`, `profile`, and
every element of `snakemake_args` may reference
`${NAME}` environment variables (e.g. `user: ${HPC_USER}`), expanded from the app
process's own environment once the file is parsed. A reference to a variable that is not
set fails the file load, and so fails boot the same way a malformed entry does. `key_path`
and `known_hosts` then also expand a leading `~` against the app host's home directory.

### `known_hosts`

The file is needed only when `known_hosts` is set, which server mode always does: a
container has no `~/.ssh` of its own. Local mode leaves it unset and relies on the user
having connected to the host once by hand, so the key sits in the default
`~/.ssh/known_hosts`. Produce the file with `ssh-keyscan -t ed25519 <host>`, or by copying the host's key out of
an existing `known_hosts` on a machine that already trusts it. Either way, the hostname the
line names must be exactly the string configured as `host`; a mismatch (an IP where `host`
names a DNS name, or vice versa) makes `StrictHostKeyChecking=yes` refuse the connection
even though the key itself is correct.

### Snakemake profile

The cluster account carries the Snakemake profile that makes Snakemake submit to Slurm.
At `create`, before anything is pushed, the app looks the profile up over ssh and reads
its `config.v8+.yaml` or `config.yaml`. The profile must carry:

- `executor: slurm`
- `jobs`
- `default-resources` naming `slurm_partition` and `slurm_account`, as a list of
  `key=value` strings or a mapping. Only a bare word or a quoted literal counts; an
  expression such as `attempt*2` is ignored. The app reads these two to place the
  environment install job (below) where the workflow's own jobs run, and leaves either
  off the install `srun` when the profile does not name it (a cluster with a default
  partition and account needs neither).

```yaml
# ~/.config/snakemake/slurm/config.yaml on the cluster account
executor: slurm
jobs: 4
default-resources:
  - slurm_partition=standard
  - slurm_account=my-account
```

A profile found nowhere refuses the run with 422 before the push, with the reason
`Snakemake profile 'slurm' not found on <host>: create ~/.config/snakemake/slurm/config.yaml
under the cluster account, for example:` followed by a starter profile like the one above.

The CLI beats the profile, and per flag rather than per key: Snakemake turns profile entries
into argparse defaults, so a run's `--set-resources` replaces the profile's `set-resources`
list entirely, including its other keys. The app merges only its own two layers (the backend's
`snakemake_args` and the run's), never the profile's.

A run's cancel and usage reach only the allocations that run submitted. The Slurm executor
names every allocation with its own run id, which the app's logger plugin records in the run's
control directory. `scancel` and `sacct` then select by that job name, never by the mirror's
WorkDir, which later runs of the same project share.

Runs launched before this version have no record of their job names, so cancelling one skips
`scancel` and usage reports nothing for it. Drain such runs before upgrading, or cancel their
jobs by hand on the cluster with `scancel`.

### Environment bootstrap

The cluster account needs no pixi. A `slurm-ssh` backend runs over one ssh session through the same shell
backend the local runtimes use, so creating a job runs one sequence and the environment is made
ready there, before the job starts:

1. **Home probe.** Under the default `~/pypsa-app` root, the first ssh call of a backend is
   `printf %s "$HOME"` on the login node, once per transport, to resolve the `~`. When it prints
   nothing the run fails with `could not resolve the home directory on <host>`.
2. **Stage.** With a bucket, the project's current version reaches the cluster's tier (see
   [With a bucket configured](#with-a-bucket-configured)). Without one, the hub sends the project
   folder (see [Without a bucket: the project folder](#without-a-bucket-the-project-folder)).
3. **Profile lookup.** The Snakemake profile is resolved on the login node, so a missing profile
   fails the run before anything is installed.
4. **pixi version check.** The binary lives at `<remote_root>/.pixi/bin/pixi`, pinned to the same
   version as the app's Docker image. When it is missing or reports a different version, it is
   downloaded from the pixi GitHub release (`curl` to a temp file, then `tar`) for the node's
   architecture (`x86_64` or `aarch64`), so a version bump in the app replaces it on the next run.
5. **Env store.** The workflow must ship a `pixi.lock`; environments install from the lockfile
   only. Each distinct lockfile-and-manifest hash gets one directory,
   `<remote_root>/envs/<hash>`, shared by every run with that hash. A `ready` file in
   it marks a finished install, and a run that finds it skips the install.
6. **Install.** Otherwise the run takes the lock by `mkdir` of `<remote_root>/envs/<hash>.lock`
   and stamps it with an owner token. The waiters poll until the `ready` file appears. The lock
   holder copies the lock files into the env directory and runs
   `pixi install --locked` as a Slurm job, inside
   `srun --ntasks=1 --cpus-per-task=2 --time=60 --job-name=pypsa-app-env`, on the profile's
   partition and account, under a remote `timeout` so an expired install is killed on the cluster
   and not only on the local ssh end. It writes `ready` only while its token still owns the lock.
   A lock older than the install deadline is reclaimed atomically by one waiter, and a failed
   install removes its half-built env directory. A failed install reports one short reason
   (`pixi install --locked failed for the workflow environment (exit N)` or `(timed out after N s)`)
   and logs the pixi output tail. A lock that stays held past the deadline, or is reclaimed
   mid-install, and an ssh failure during the pixi bootstrap are transient and retried; a
   symlinked lock file, a missing `pixi.lock`, a failed bootstrap command and a failed or
   timed-out install fail the run.
7. **Control files.** The logger plugin, the wrapper script and the
   commit the app hands over are written into the run's `.pypsa-app/` control directory on the
   cluster.
8. **Detach.** The wrapper starts under `setsid`, in the run's directory.

The install is a job because a warm `pixi install` spawns enough threads to hit the login
node's per-user task cap (`TasksMax=500` on zecm) and crash. Every `pixi run` in the wrapper
passes `--no-install` against `<remote_root>/envs/<hash>`, so nothing after the install step
mutates the environment. A remote environment mutated by hand is outside the contract.

The install job points `PIXI_CACHE_DIR` at `<remote_root>/.cache/pixi`, which `create` makes
before `pixi install` runs. Slurm gives each job an empty `/tmp`, so a node-local
cache would be downloaded afresh on every install. The cache also has to share a
filesystem with the env store, or pixi copies packages into each environment instead of
hardlinking them. `pixi_cache_dir` overrides the path for a shared filesystem whose file
locks misbehave with pixi's cache.

The run log carries one line for the environment, from the wrapper:

```
[pypsa-app] environment <remote_root>/envs/<hash>
```

A setup failure raises at `create` and ends the run as failed with one of these reasons:

- `pixi <version> could not be installed under the cluster account`
- `the workflow has no pixi.lock; environments are installed from the lockfile only`
- `pixi install --locked failed for the workflow environment (exit <n>): <output tail>`
- `pixi install --locked failed for the workflow environment (timed out after <n> s)`
- `the environment install lock was reclaimed by another install`
- `another install of this environment did not finish in time`

### With a bucket configured

A server deployment has a bucket, and a `slurm-ssh` run there works from the project's snapshot
instead of syncing the workdir:

1. **Materialise.** Before Snakemake the wrapper materialises the project's current version onto
   the cluster's site tier. A file already on the cluster with the right hash is adopted, so a
   first run on a cluster that already holds earlier downloads keeps its retrieved data and cutouts.
   The cluster gets the files and tracked symlinks, never a `.git` or the git bundle.
2. **Propose.** After Snakemake the wrapper walks the run's tree and writes the proposal and its
   new blobs into the control directory and the site tier. Delivery then uploads the blobs by
   presigned URL and posts the proposal to the hub, which merges it into the project's current
   version. Failed and cancelled runs propose what they produced.
`PYPSA_APP_STORE_EXCLUDE_PATTERNS` is the one way to keep paths out of the store. It takes fnmatch patterns, matched
as prefixes, and is added to the built-in exclusions (the engines' directories, `.pixi/` and
the runs' control directories under `.pypsa-app/`, so a run's control directory and its token never enter the store).

The cluster reaches the hub and the bucket directly. The worker passes it the hub's host from
`PYPSA_APP_STORE_APP_URL` (`PYPSA_APP_APP_BASE_URL` when unset) and a per-run token, so that URL must name an address the
login node can reach over https (plain http works only for a loopback host), and the bucket endpoint must resolve there too. SSH carries launching, polling, cancelling and the
delivery retry: when the bucket or the hub is down at the end of a run, the run turns terminal
with `delivery` `pending`, the proposal file stays in the control directory, and a `delivery`
worker job re-runs the delivery over SSH until the hub lands it. Until then the hub refuses a new
run on the project. The hub takes a proposal only from a run that is live or pending publish, and it
accepts every pending run, so several runs of one project can each land, merged by path ownership.
A token of a delivered run, or of a run with nothing to publish, is refused with 403.

### Without a bucket: the project folder

Local mode has no bucket. The project folder itself goes to the cluster over `rsync` and ssh, and
what the run changed comes back into it. The cluster is given no run token, and there are no
versions or snapshots of the folder.

**Sending.** Before the run the hub makes the mirror match the folder. Only files whose content or
mode differs from what the mirror holds are sent. A file absent from the folder is removed from the mirror, so a
local deletion reaches the cluster. The hub then records what it sent in
`.pypsa-app/runs/<run id>/`. If the folder keeps changing while it is sent, the run fails.

A file link into the hub's store is sent as the file it stands for. A link inside the project is
made as a link in the mirror, over ssh. An empty folder is made there too, but one that is empty
after the run is not fetched, and deleting it locally does not remove it from the mirror.

Left out in both directions:

- `.git` at any depth, `.pixi/` and the app's own `.pypsa-app/`;
- Snakemake's working directories under `.snakemake/`, such as `locks/`, `conda/` and `storage/`;
- the patterns of `PYPSA_APP_STORE_EXCLUDE_PATTERNS`, except for the config and record the app
  writes into `runs/<run id>/`;
- the `*.record/` directories the app converts networks into;
- the top-level `katalog/`, the runs attached from the Katalog;
- links that lead out of the project, apart from links into the store, and special files.

The mirror keeps what it has under `.snakemake/`, `.pypsa-app/` and the `keep` paths of the
workflow's `workdir-layout.yaml`, even when it is absent from the folder. The one exception is
Snakemake's marker of an unfinished output that has since been finished in the folder.

**Retrieved inputs stay on the cluster.** The app's built-in workflow profile declares the
directories a workflow retrieves into (`data/` and `cutouts/` for pypsa-eur). Files there are
never fetched and never removed from the mirror. A local copy of such a file is still sent. In
local mode you cannot open retrieved inputs from the app.

**Fetching.** After the run the hub fetches the files and links the run created or changed, and no
others. Cached rule outputs, which link into the cluster's store, arrive as regular files. A link
that leads out of the project is not fetched, and the run's delivery note counts it. The files
wait in `.pypsa-app/runs/<run id>/incoming/` until they are applied. Nothing is fetched while the
run's stop is still pending. Failed and cancelled runs bring back what they produced.

**Conflicts.** Your edits and deletions win. A file from the run is written only where the local
file still has the content that was sent, where there was none then and there is none now, or
where it already equals the run's file. Otherwise the local state stays, also a deletion, and the path is listed in the
run's `files_not_applied`. A file the run deleted is never deleted locally, with one exception:
an output that Snakemake had marked as unfinished before the run, and that the run finished as
`temp()` or failed to make. Its unfinished local copy goes together with the marker, unless you
changed it since it was sent. The applied files are
[committed](workdirs.md#history) as the run's. The app touches no git state of the user's.

The run's version of a file that was not applied stays in the cluster mirror until the next run.

**A pending delivery.** A run whose files cannot be delivered has `delivery` `pending` and says
why in `delivery_note`. A `delivery` worker job retries with backoff, and the project refuses a
new run until the files are in. This happens when:

- the cluster or its storage cannot be reached, for example an unmounted file system;
- the project folder is missing, or is no longer this project's. Put it back, or open it at its
  new place, and the files follow. Fetching never creates the folder;
- the project's [history](workdirs.md#history) refuses a file, for example one over the upload
  limit.

If the run's mirror or the record of what was sent is gone, nothing is left to deliver. The run
ends with `delivery` `none` and a note. A run that sent nothing settles without a delivery.

The cluster's output cache reads from the hosted instance named by `PYPSA_APP_APP_UPSTREAM_URL`.

#### The shared output cache

Snakemake's output cache goes through the `pypsa-app` storage plugin, which the run wrapper
binds to a tier root: `<remote_root>/.cache` on a cluster, `<PYPSA_APP_STORE_LOCAL_DIR>/tier` on the hub.
The hub tier is one directory beside the store's `.views/`, so a run VM binds it as one
mount and its renames out of `tmp/` stay on one filesystem.
The plugin claims `pypsa-app://` and, in this phase, takes only an empty host. Entries
are stored by content, so two keys with the same bytes cost one copy. The layout under the
tier root is the contract a storage plugin or bucket reads:

- `objects/<aa>/<sha256>`: one blob per distinct content, `<aa>` the hash's first
  two characters. Blobs are read-only (mode 0444); the site sweep deletes unused ones (see
  [Eviction](#eviction-on-the-cluster)).
- `index/<key><ext>`: the pointer of a file entry, one line `<sha256> <size>\n`
  with the lowercase hex hash and the size in bytes. A directory entry gets a pointer tree
  `index/<key>/`, one pointer per regular file inside it, at the file's path within
  the entry. A pointer exists only once its blob does.

A cached output is an absolute symlink to its blob. Storing links the file into the store
as a hardlink and falls back to a copy when the filesystem refuses. Runs write no new
entries under `output-cache/`. A workflow whose Snakemake lacks the cache hook runs
without a cache and says so on the console. On a cluster only rules that run in the main
Snakemake process store, such as local rules: a job submitted to Slurm gets no bare
`--cache`. Any cached rule still hits, since the main process looks up the cache before
it submits a job.

#### Eviction on the cluster

The hub's site sweep (see [workdirs.md](workdirs.md#eviction-and-retention)) also sweeps each
active `slurm-ssh` login node, once per pass and per backend, over one ssh command that runs a
POSIX `sh` script. The login node needs no python. The worker writes a plan file with the live
mirrors and the lock hashes of the hub's project workdirs, and the script applies the same rules
as the hub: an object's last use is the later of its record under `.cache/uses/` and its ctime,
idle objects go first, then the least recently used down to `cache_cap_mib`.

- **Blobs** of the cluster tier under `.cache/objects`. A deleted blob takes its `.cache/index`
  pointer and the output cache file that shared its inode. Blobs linked from a live mirror
  (directly or through a pointer), or named by an undelivered `proposal.json` under any mirror's `.pypsa-app/runs/*/` are
  kept.
- **Mirrors** `<remote_root>/<project id>`,
  removed when idle for `idle_days`. No other directory is removed as a mirror, so a mirror left in the earlier
  `<basename>-<digest>` naming stays until you delete it by hand on the login node. A mirror of a
  project with a run that is not settled or whose delivery is pending, a run control directory without
  an exit code, or an undelivered proposal is never removed.
- **Environments** `<remote_root>/envs/<hash>`, removed when no project's current lock hash names
  them and their `ready` file is idle for `idle_days`. The script takes the install lock first,
  so an install in progress is never cut. When a project's lock cannot be read, only the idle time
  protects its environment.

A later run that needs an evicted blob gets it from the bucket, or runs its rule again. A
retrieved input held only on the cluster is gone once its blob is evicted or its mirror is
removed, and the next run retrieves it again. A failing backend is logged and does not stop the
others.

#### The shared tier

When a bucket is configured (`PYPSA_APP_STORE_BUCKET_*`), the app serves a second tier over HTTP under
`/api/v1/store`, and the storage plugin reads and writes it. Blobs sit flat at `objects/<hash>`
in the bucket, and a pointer maps a name to blobs. Reads need no credential. Pointer writes and
uploads need the run's bearer token (`Authorization: Bearer <token>`), which is valid while the
run is live and for `PYPSA_APP_RUNS_TOKEN_GRACE` seconds after. A snapshot proposal also needs the token's run
to be live or pending publish. Without a bucket the routes do not exist.

`{name}` is `<key><ext>`: no `/`, not `.` or `..`, at most 255 characters. Tree paths are
relative POSIX paths without `..`. Hashes are lowercase hex sha256.

| Route | Answer |
| --- | --- |
| `GET /store/pointers/{name}` | `200 {"files": [{"path", "hash", "size"}], "created_at"}`, or `404`. A file is one entry with path `""`, a tree one entry per file. |
| `PUT /store/pointers/{name}` | Bearer. Body `{"files": [...]}`. `200 {"written": bool}`; `401` on a missing, unknown or expired token; `422` when a hash is absent from the bucket, its size differs or a chunked blob lost a part, and when the distinct blobs exceed `PYPSA_APP_STORE_CACHE_CAP_BYTES`; `409` when the name is bound to other files (first writer wins, an identical rewrite gives `written=false`). An evicted name stays bound although its `GET` answers `404`: the same files bring it back with `written=true`, other files get the `409`. |
| `GET /store/objects/{hash}` | `307` with `Location` a presigned GET when a public pointer names the hash and the bucket holds it, else `404`. |
| `POST /store/uploads` | Bearer or session. Body `{"hash", "size"}`. `{"state": "present"}` when the bucket holds the blob, `{"state": "single", "url"}` for a blob up to `PYPSA_APP_STORE_PART_SIZE`, or `{"state": "chunked", "part_size"}` above it. |
| `POST /store/uploads/parts` | Bearer or session. Body `{"hash", "size", "parts": ["<sha256>", ...]}`. `{"urls": [url | null]}`, one presigned PUT per part, `null` where the part is already in the bucket. |
| `POST /store/uploads/complete` | Bearer or session. Body `{"hash", "size"}`, plus optional `parts` for a chunked blob. `200 {"state": "present"}`; `422` when the bucket's size differs, leaving the object in place. |

A blob holds at most `PYPSA_APP_STORE_MAX_BLOB_BYTES` bytes (default 50 GiB): the three upload
routes answer `422` to a larger size. A blob has at most 10,000 parts, and a pointer or a snapshot
at most 100,000 files.

A run holds at most 200,000 pending uploads, one per digest it was handed an upload for and has not
committed. An upload route that would pass this answers `422 a run holds at most 200000 pending
uploads`; asking again for a recorded digest passes.

A project joins one chunked blob at a time. A `complete` with `parts` that arrives while another of
the same project is joining answers `429 an upload of this project is being completed, try again`
with `Retry-After: 30`, and the client sends it again. A `complete` without `parts` never waits.

A blob up to `PYPSA_APP_STORE_PART_SIZE` bytes (default 5 GiB, the AWS single-PUT limit) is one presigned
PUT to `objects/<sha256>`. A larger blob is chunked in two steps: the first call answers
`chunked{part_size}`, the client hashes each part, and `POST /store/uploads/parts` returns a presigned PUT
for each part. A presigned PUT needs the part's checksum up front, which is why negotiation takes
two steps. Each part is an ordinary `objects/<part sha256>` blob, and `complete` verifies the parts,
streams them once to check that they join to the blob's sha256, and writes the chunk list. Until #643, `GET /store/objects/{hash}` streams a chunked blob through
the api instead of redirecting. Each URL signs `x-amz-checksum-sha256`, so the PUT must send that
header with the base64 of the raw sha256 digest, and the bucket refuses bytes that do not hash to
the name they are stored under. The bucket must enforce the header: Garage ≥ 1.0 and AWS S3 do.
Pointer writes record the writing run and the tier `public`.

The storage plugin (standard library only) talks to these routes when the query
carries a host, `pypsa-app://<host>/<key><ext>`. The base URL is `https://<host>/api/v1/store`,
or `http://` for `localhost`, `127.0.0.1` and `::1`. On a local miss, `exists()` looks up the
pointer, fetches each missing blob without a credential into `tmp/<uuid>.part`, checks its hash
and size against the pointer, then moves it to `objects/<aa>/<hash>` and writes the local
pointer. Any failure there is a miss and the job rebuilds. `store_object()` stores locally, and
with a token (`SNAKEMAKE_STORAGE_PYPSA_APP_TOKEN`) uploads each blob and writes the pointer. The
first unreachable answer (a connection error, a timeout, a 5xx or any unexpected status) logs one
warning and the plugin stays local-only for the rest of the run; a PUT the bucket refuses counts as
one. A `422` keeps that output local with a warning
and the plugin stays online. It uploads nothing it fetched from the tier.

#### The bucket layout

The bucket is the source of truth for project content and the cache, and every key is a content
hash or a version, so nothing is ever overwritten with different bytes. Phase 4's `reindex`
rebuilds the database from the two index objects below.

- `objects/<sha256>`: a single blob, or one part of a chunked blob.
- `chunks/<sha256>`: the chunk list of a blob above `PYPSA_APP_STORE_PART_SIZE`, keyed by the whole blob's
  hash: `{"size": <int>, "part_size": <int>, "parts": [{"hash": "<sha256>", "size": <int>}]}`.
- `projects/<project_id>/snapshots/<version:010d>.json`: the snapshot index of one version.
- `index/pointers/<tier>/<key>.json`: the cache pointer index of one name.

Both index objects are canonical JSON: keys sorted, no whitespace, files ordered by path, so equal
content gives equal bytes. Timestamps are ISO 8601.

Pointer index, `index/pointers/<tier>/<key>.json`:

```json
{"tier": "public", "key": "<name>", "run_id": "<uuid>" | null,
 "created_at": "<iso8601>",
 "files": [{"path": "<relpath or ''>", "hash": "<sha256>", "size": <int>}]}
```

Snapshot index, `projects/<project_id>/snapshots/<version:010d>.json`:

```json
{"project_id": "<uuid>", "version": <int>, "bundle_hash": "<sha256>" | null,
 "refs_digest": "<sha256>" | null, "origin_url": "<str>" | null,
 "pinned_ref": "<str>" | null, "git_sha": "<hex>" | null,
 "tracked_links": {"<relpath>": "<target>"},
 "run_id": "<uuid>" | null,
 "cause": "run|turn|upload|write|backfill",
 "created_at": "<iso8601>",
 "files": [{"path": "<relpath>", "hash": "<sha256>", "size": <int>,
            "mtime_ns": <int> | null, "mode": <int> | null, "tracked": <bool>}]}
```

`bundle_hash` names the git bundle blob that carries the workdir's `.git` history, with
`refs_digest` fingerprinting its refs. For a project filled from a template that bundle holds only
what the project added, and restores on top of the template's bundle, which the snapshot API names
as `base_bundle_hash`. The index does not record it, as the hub derives it from the project's
template. After a database reset, restore the `workflow_templates` rows, their holder projects and
each project's `template_id` before `reindex`, or such a bundle has no known base and cannot be
restored into an empty workdir.

The dev and test stacks run a single-node Garage (`compose/garage/`) as this bucket, set up by the
one-shot `garage-init` service. Production names its own through `PYPSA_APP_STORE_BUCKET_*`, which
server mode requires.

A file the hub holds only as a dangling tier link lists as a file with its size.
Downloading it through the project or run output download route fetches it on demand,
whatever its size. A blob gone from every source answers 404 `blob_gone`. While a run of
the project is live, a file not on the hub answers 409 `live`.

A fetched file lands in the hub's content-addressed store at
`<PYPSA_APP_STORE_LOCAL_DIR>/tier/objects/<aa>/<sha256>`, which defaults to a directory inside the data
directory. Objects are immutable, and nothing deletes a store object. The workdir path becomes a symlink to the object, so a
second project holding the same bytes links to it without another transfer. If the
bytes that arrive differ from the recorded hash, the store keeps them under their real
hash and the fetch reports the mismatch.

## Workflow layout: `workdir-layout.yaml`

A workflow repo can declare which of its trees matter to the app in a root `workdir-layout.yaml`,
tracked alongside the workflow. It is read from the project's checkout when a run is created
and the list is stored on the run. One optional key, a list of strings; unknown keys and wrong
types are errors.

```yaml
keep:
  - /benchmarks/
  - /.snakemake/
```

- `keep`: trees the cluster owns, such as a generated cache like `benchmarks/` or `.snakemake/`.
  A run stores the list.

A file that is malformed (invalid YAML, an unknown key, a non-list or non-string entry) refuses
the run with a 422 naming `workdir-layout.yaml` and the key, on every backend. The file is read
and stored on every run; the local backend stores the list but acts on none of it.

## Remote host requirements

The login node needs: a GNU userland (the status/tail probes use GNU-specific `stat -c`,
`find -printf` and similar, not available on BSD/macOS), `setsid`, `rsync`, `curl`, `tar`,
GNU `find`, `sha256sum`, `timeout`, hardlinks (`ln`) within `<remote_root>/.cache`, the Slurm client commands (`srun`, `scancel`,
`sacct`, `sinfo`), a `remote_root` writable by `user`, and the Snakemake profile
described above. No root access on the cluster is
needed, and pixi need not be installed: the app bootstraps it.

Network: outbound https from the login node to `github.com` (the pixi release), and from
the compute nodes to `conda.anaconda.org` and `prefix.dev` (the packages the install job
fetches).

## Health probing and boot behavior

Boot never probes a configured backend: a `slurm-ssh` entry gets its `compute_backends`
row from the file alone, appears in `GET /api/v1/runs/backends`, and a user with access to it
can create a run against it, whether or not the login node is actually reachable right now.
That run is accepted and queued; it only fails once the run job actually reaches the host,
and its first ssh call fails instead: the `$HOME` probe under the default `~`-rooted `remote_root`, or the control-file `stat` for an absolute root. `GET /health`'s `checks["exec_host"]`
probes the exec host and reports its runtime (detail `unsafe-process` or `microvm <digest>`;
`PYPSA_APP_RUNS_EXEC_RUNTIME`, pinned to `unsafe-process` in local mode, where it is not probed), not a probe of any backend -- a lying config fails the run
itself, not this check.

## Choosing a backend from chat

The assistant picks a backend by its `name`. Each turn lists the backends the user may run
on in the project instructions whenever there is more than one, the default marked, and the
`run_config` tool takes one of those names as
`backend`. The app resolves it against the user's own list, so an unknown or restricted
name is refused with the same 403 as the human route. Left out, a run lands on the entry
marked `default: true`, else the only backend, else the local sentinel; with several
non-local backends and no default the run is refused until one is named. Bundles resolve the same way and run there.

## Local mode

Local mode reads `data_dir/backends.yaml`, parsed and synced exactly like server mode and
appended after the reserved `local` sentinel. An entry needs only the ssh alias:

```yaml
# data_dir/backends.yaml
backends:
- name: hpc
  type: slurm-ssh
  host: hpc
```

The system `ssh` resolves user, key and host key from `~/.ssh/config` and the default
`~/.ssh/known_hosts`, and the run's directory lands under `~/pypsa-app` on the cluster. Two rules:

- Connect once by hand first (`ssh hpc`). The app runs ssh under `BatchMode=yes`, so an
  unknown host key refuses the connection instead of prompting.
- On a cluster with a quota-limited home, set `remote_root` to a scratch path.

A passphrase-protected key works as long as the running ssh agent holds it: ssh never
prompts under `BatchMode`, but it still offers the agent's keys.

The assistant can write the entry for you: ask it to add a cluster by its alias and it
calls `add_backend`, which probes `ssh <alias>` and `sinfo` from the app process, appends
the line above to `data_dir/backends.yaml` (keeping your comments and other entries as
they are), and makes the backend runnable at once, no restart needed. A failed probe
writes nothing and shows ssh's or Slurm's own message. It also reports whether the
Snakemake profile exists on the cluster, with a starter `config.yaml` when it does not.
The tool exists only in local mode.

The system `ssh` reads `~/.ssh/config`, and OpenSSH applies the app's command-line options
to the destination only, never to a jump host. So a cluster reachable only through a jump
host gets a `Host` alias with `ProxyJump` there, and the entry names that alias as `host`:

```
# ~/.ssh/config
Host hpc
  HostName login.hpc.example.org
  ProxyJump gateway.example.org
```

A registered directory (`pypsa-app ~/my-study`) may run on the entry. Its working tree goes to
the cluster as a snapshot with a bucket, and as the folder itself without one. The
app never touches the user's HEAD, branches or index, and keeps its [history](workdirs.md#history)
on its own ref. See
[Without a bucket: the project folder](#without-a-bucket-the-project-folder).

### Pinning the key and host explicitly

An entry may still name everything itself, bypassing `~/.ssh/config`. Tilde paths keep it
portable across machines:

```yaml
# data_dir/backends.yaml
backends:
- name: hpc
  type: slurm-ssh
  host: hpc
  user: jdoe
  key_path: ~/.ssh/id_ed25519
  known_hosts: ~/.ssh/known_hosts_hpc
  remote_root: /scratch/jdoe/pypsa-app
```

With an ssh config alias as `host`, the pinned `known_hosts` carries the login node's key
under the alias's resolved `HostName`, while a jump host's own key lives in the default
`~/.ssh/known_hosts`.

## Compose example

A real cluster reaches a compose stack as one read-only directory mounted at the same path
in `api` and `worker`, holding the backends file, the private key and the
`known_hosts`, none of them in the repository. A deployment adds an overlay like this on
`compose/compose.yaml`:

```yaml
services:
  api:
    environment:
      PYPSA_APP_RUNS_BACKENDS_FILE: /etc/pypsa-app/cluster/backends.yaml
    volumes:
    - /etc/pypsa-app/cluster:/etc/pypsa-app/cluster:ro

  worker:
    environment:
      PYPSA_APP_RUNS_BACKENDS_FILE: /etc/pypsa-app/cluster/backends.yaml
    volumes:
    - /etc/pypsa-app/cluster:/etc/pypsa-app/cluster:ro
```

The entry names the other two files by their container paths, which are the host paths too:

```yaml
# /etc/pypsa-app/cluster/backends.yaml
backends:
- name: hpc
  type: slurm-ssh
  host: login.hpc.example.org
  user: ${HPC_USER}
  key_path: /etc/pypsa-app/cluster/id_ed25519
  known_hosts: /etc/pypsa-app/cluster/known_hosts
  remote_root: /scratch/pypsa-app
  profile: slurm
```

The key must be readable by the container's `appuser`: a bind mount keeps the host file's
own owner and mode, and the image changes no ownership at boot. Own the key by
uid 1000 with mode `0400`; a key `appuser` cannot read, or one group- or world-readable
that ssh refuses outright, surfaces only as a run that fails at its first ssh call. Place
the directory before the first deploy with the mount: Docker creates a missing bind source
as an empty root-owned directory, and a `PYPSA_APP_RUNS_BACKENDS_FILE` naming a missing file refuses to
boot.

The run body executes in the worker child, not `api`: it rebuilds the backend from
`PYPSA_APP_RUNS_BACKENDS_FILE` independently at run start, so both containers need the same environment
and mount, or every Slurm run fails on an unset `HPC_USER` or a missing key file even
though `api` boots and lists the backend fine. `user` may equally be written literally.
