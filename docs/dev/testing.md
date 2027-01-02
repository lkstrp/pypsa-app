# Testing

`make check` runs the backend and frontend unit suites. This page covers what needs a docker
daemon, a KVM host or the compose stack. Markers and their defaults are in `pyproject.toml`.

## Writing tests

- Each behaviour is tested once, at the cheapest level that observes it.
- Route tests own HTTP concerns (status, auth, cookies, rate limits, response shape), and service
  and unit tests own logic.
- Tests that differ only in literals are parametrized.
- Setup uses the support builders: `tests/support/users.py` (`add_user`, `seed_user`,
  `add_project`, `add_member`) for users and projects, and the session helpers in `tests/support`.
- A status-only or existence-only test is redundant when another test already covers its path.
- There is no line-count or file-size rule.
- The session's data folder is temporary (`tests/support/data_folder.py`), and touching the real one
  fails the test.

## Costly setup

Converting a network to a record takes seconds of CPU, copying one takes milliseconds.
`built_once` in `tests/support/shared.py` lets the first worker that asks build a folder and hands
it to every worker of the session. Copy from it, never write to it.

- `tests/support/networks.py` and `tests/support/record_copies.py` hold the ready made records.
- The statistics fixtures (`tests/recordstats/fixtures.py`) are shared the same way. `group_of`
  keeps the tests of a fixture on one worker, where they share its open records and answers. Costly
  tests name a `part` to get a group of their own, since the longest group bounds a run.

## Real backends

Tests that touch the database run on both dialects (`[sqlite]` and `[postgres]`), and the tests
that need a real redis skip when none is available. The session starts Postgres, redis and Garage
(S3) itself with testcontainers, once per session and shared by every xdist worker.

Each worker runs the alembic migration once per dialect. `engine_db` then starts every test on a
fresh copy of that schema (`install_schema` in `tests/support/schema.py`), a new Postgres database
made from a template or a new SQLite file. A test about the migration itself takes `db_engine`, an
empty database, and migrates it for real.

- **Auto-detect.** With a reachable docker daemon all real legs are on. Without one, and
  without a pin, they skip and the session prints one summary line naming the skipped legs and the
  docker error.
- **Pin.** `PYPSA_APP_TEST_BACKENDS=sqlite|postgres|both` sets the legs explicitly. `sqlite`
  starts nothing and skips the real redis legs; `postgres` and `both` start Postgres and redis.
  `PYPSA_APP_TEST_REDIS=fake|real` overrides redis alone.
- **Require.** A pin that names a real leg implies require: if its backend cannot start, the
  session fails instead of skipping. `PYPSA_APP_TEST_REQUIRE_POSTGRES=1` and
  `PYPSA_APP_TEST_REQUIRE_REDIS=1` do the same without a pin, as `PYPSA_APP_TEST_REQUIRE_SLURM`
  and `REQUIRE_KVM_TESTS` do for their suites. CI sets the pin to `both` and all three switches.
- **Overrides.** `TEST_POSTGRES_URL` and `TEST_REDIS_URL` win over everything: no container
  starts for that backend and the URL is used. Both get per-worker isolation, so the override
  Postgres user needs `CREATEDB`, and the override redis needs a database per worker (worker `gwN`
  uses database `N+1`, so `-n 4` needs at least 5; the default is 16, raise it with
  `--databases`).
- **S3.** Garage follows the other legs: the `sqlite` pin starts no Garage, and
  `PYPSA_APP_TEST_S3=moto|real` overrides it alone. `PYPSA_APP_TEST_REQUIRE_S3=1` (or
  `PYPSA_APP_TEST_S3=real`) makes a Garage that cannot start fail the session. Without Garage
  the store bucket falls back to moto. `TEST_S3_URL` wins over everything and starts nothing. Its
  format is `http://<key id>:<secret>@host:port/?region=<region>`. The key behind it needs
  create-bucket rights, and the suite empties the `store-<worker>` buckets it owns, so point it
  at a throwaway server.
- **Ryuk.** testcontainers' Ryuk reaper removes the containers even when a worker or the
  controller crashes. On a docker-out-of-docker runner it cannot mount the socket: set
  `TESTCONTAINERS_RYUK_DISABLED=true`. On Colima, set
  `TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock` so local Ryuk finds the socket.

Every main push tags `ghcr.io/lukas-develops/pypsa-app{,-vm,-console}` with `sha-<short sha>`.
The nightly Cleanup packages workflow deletes `sha-*` tags and untagged digests older than 30
days, never `main`, `latest` or release tags. A downstream pin should name both the `sha-` tag
and the digest and be bumped within 30 days; a pin that has to last longer should use a release tag.

## Sharding

The PR tier targets about 15 minutes wall across five shards; a test over about 30 s on its own
carries `slow`. `PYPSA_APP_TEST_SHARD=i/n` reproduces shard `i` of `n` of the PR run locally.

## KVM

Sandbox tests carry `pytest.mark.kvm` and are skipped without a usable `/dev/kvm` and a guest
image. `REQUIRE_KVM_TESTS=1` turns the skip into a failure; the CI sandbox job sets it so a
collection bug that silently drops every `kvm` test fails instead of passing green. `make guest-image`
builds the guest tarball `data-exec/guest-image/guest.tar` that the microVM tests boot.

## Stack suites

The black-box integration suite (`tests/integration/`, HTTP only) and the Playwright e2e suite
(`e2e/`) run against the compose stack from `make test-stack-up`. In CI they share one stack
boot: e2e runs first, then integration.

**Pixi caches in CI.** Pushes to main seed the pixi package caches of the microvm and slurm
stacks, keyed on the fixture's lockfile (`tests/integration/fixtures/workflow/pixi.lock`), and
merge-queue runs restore them. A warm cache installs the fixture environment without building its
snakemake fork from source. A PR that changes the lockfile installs cold in its own queue run.

**Map scenes.** The `maps` Playwright project (`e2e/maps/`) screenshots the deck.gl and maplibre
map against committed baselines (`*-maps-linux.png` beside each spec). It runs only through
`make test-e2e-maps`, in the official Playwright image forced to `linux/amd64` (swiftshader
supplies WebGL2), so a baseline made on an arm64 Mac matches the x86 CI runner. `make test-e2e`
runs the `chromium` project only. Regenerate against a running stack with
`make test-e2e-maps MAPS_ARGS=--update-snapshots` and commit the PNGs.

**Documents.** E2E specs create reports and maps through `createDocument` in `e2e/helpers/api.ts`
and read them through `documentPath`; the old `/reports` and `/maps` routes are gone. Backend tests
build a report with `tests/support/documents.py::add_report`; the service cases live in
`tests/backend/services/documents/` and the route cases in
`tests/backend/api/routes/projects/test_documents.py` and `tests/backend/api/routes/test_map_sources.py`.

**Design screenshots.** `make screenshots` brings up the test stack and runs the `screenshots`
Playwright project (`e2e/screenshots/design.spec.ts`). It seeds a fresh project with the fixture
network, the fixture workflow and one settled run, a map and a report, then stubs an assistant reply
that opens them on the stage. It writes the start screen, workspace, run, projects, settings and
admin screens as `<stem>-<width>-<scheme>.png` (1280 and 1920 wide, the floating inspector and chat at 800, light and dark) into
`frontend/screenshots/`, which is gitignored. CI does not run it. The stack stays up for warm reruns,
so `make test-stack-down` afterwards. A visual check runs this exact command.

The integration suite runs in two shapes:

- **unsafe-process**, on a host without `/dev/kvm`, selected by `compose/dev.env` (the committed
  `compose/.env` has execution off): tool calls and workflow runs execute directly
  in the containers, and the tests taking the `sandboxed_stack` fixture skip.
- **sandboxed**, on a KVM host: the stack comes up under `microvm` and the `sandboxed_stack` tests
  run for real. `PYPSA_APP_TEST_REQUIRE_SANDBOX=1` fails those tests instead of skipping them when
  the stack isn't sandboxed; the KVM job sets it.

The stack's assistant talks to a scripted fake model (service `fakellm` in
`compose/compose.test.yaml`) instead of a real provider.

**A second stack.** `COMPOSE_PROJECT_NAME=x APP_PORT=18000 FILE_HOST_PORT=18001 make test-stack-up`
boots a stack beside a running default one.

**Slurm.** `STACK=slurm make test-stack-up` adds a single-node slurmctld/slurmd/slurmdbd fixture
cluster (`tests/integration/fixtures/slurm/`) for the `slurm-ssh` compute backend, and
`STACK=slurm make test-integration` runs only the `slurm` tests.
`PYPSA_APP_TEST_REQUIRE_SLURM=1` turns the `slurm_backend_id` fixture's skip into a failure when
the stack was booted without `STACK=slurm`; the Slurm CI job sets it. The fixture account ships no
pixi and a `slurm` Snakemake profile, so the suite covers the bootstrap from nothing. The site
step speaks plain http only to a loopback hub host, and the stack's `PYPSA_APP_APP_BASE_URL` is
`localhost:<APP_PORT>`, so the fixture's entrypoint forwards that loopback port to the api, while
Garage resolves by its service name.

**Slurm behind a local-mode hub.** `STACK=slurm-local make test-stack-up` boots the same cluster
behind an api running `PYPSA_APP_MODE=local` on SQLite (`compose/compose.slurm-local.yaml`): no
Garage, Postgres, Redis, server worker or exec host, and no sign-in.
`STACK=slurm-local make test-integration` runs the `slurm_local` tests, which send the
registered checkout to the cluster and check the files that come back. `PYPSA_APP_TEST_REQUIRE_SLURM=1`
makes a stack that is not a local-mode hub a failure, and the CI leg sets it.

**Bootstrap credentials.** Both stack suites create the first admin through
`POST /api/v1/auth/setup`, which succeeds exactly once per database; whichever suite runs second
falls through to `/auth/login`. Both read the credentials from `tests/fixtures/stack_user.json`,
so there is one place to change them.

**Fixture workflow.** Runs are exercised against a fixture Snakemake workflow in
`tests/integration/fixtures/workflow/`. `scripts/build_fixture_template.sh` commits it with fixed
dates and packs a depth-1 template tree under `data/fixture-templates/`, plus a knowledge tree
registering `fixture-workflow` (identity `https://fixtures.invalid/workflow.git`, which nothing
fetches) and a writable full checkout in `data/fixture-checkout/` that the slurm-local stack
registers. The stack's default model is `fixture-workflow`, so a new project binds the template and
fills on its first file read. The script empties and refills the mounted directories, never replaces
them, so the bind mounts stay valid. `make test-stack-up` re-runs it, safely, once the stack is
already up.

**Re-runnable.** Both stack suites run against a stack that is never reset: unique names
everywhere, no assertions on list length or emptiness.

## Race tests and patches

Monkeypatch only `BOUNDARY` stubs at the process edge. To test a race, put
`checkpoint("<area>.<moment>")` in production code at the moment the competing action
must land. Name the moment, not the function. In the test, `at_checkpoint(name, fn)`
runs `fn` on the first hit and fails the test if the checkpoint is never hit.

A callback that needs the database opens its own `new_session()`. Fault injection
raises from the callback. Assert on outcomes (the blob survives, the head is not
lowered), not on which private functions ran. The `GRANDFATHERED` table in
`tests/structure/test_patch_allowlist.py` only shrinks.

## Benchmarks

`make bench` runs the `benchmark`-marked read-path cases in `tests/benchmarks`, each module serially
in its own `uv run --no-sync pytest -m benchmark <module> -v` process. Never add `-n`: parallel
workers skew the timings. The `scale` record (8760-snapshot full-year network) is built into the
gitignored `.pytest_cache/d/statistics-scale` on first use, which takes minutes, and its export
peaks near 46 GB of memory. A full run takes 70 to 90 minutes.

The case `page.network.year` (`tests/benchmarks/test_network_page.py`) renders every figure of the
network page once, in a fresh process with a cold record cache, so its `peak_rss_mb` is its own. Its
record is the same year in 2,190 steps of 4 hours, cached beside the `scale` record (about 13 s and
1.7 GB of memory to write). Map tiles are switched off. Each query's time is in the case's
`parts`, and the case fails when the page no longer issues 22 queries.

Every run merges its cases into `.pytest_cache/d/benchmarks/results.json`; `make bench` clears the
file first. Budgets are literals in `tests/benchmarks/budgets.py`; a case without one is measured
and never fails.

The convert timings in `tests/benchmarks/test_convert.py` include about 3 s for starting the
conversion process, and its writer runs with 1 GB and 2 threads. Expect them to be higher than the
numbers from before. The peak memory is the larger of the spawned process and the conversion
process.

Budgets are never lowered, with one exception (#1560): the first datarecord pin bump that cuts
cold-open time re-records `open.first_views.small` and `open.first_views.scale` downwards on the
Apple M1 Pro, under the usual `max(0.02, 3 x p95)` rule in `budgets.py`, because those budgets
include datarecord's owner-map fold on the first attribute read, about 0.3 s on a cold small open.

The Scale suite (`make test-scale`, `tests/recordstats/test_scale.py`) follows the same rule from now
on. A re-recorded metric budget is `max(0.02, 3 x t)`, t being the higher of two runs on the M1 Pro
of the time the test asserts on (the fastest of its repeats, the `seconds` junit property). Only
budgets over in the nightly get re-recorded.

## Redundancy

`tools/coverage_redundancy.py` nominates tests whose branch coverage other tests already provide, and
diffs two coverage runs. It is not part of the default pytest run and has no CI job.

```sh
uv run python -m tools.coverage_redundancy collect --label api -- tests/backend/api
uv run python -m tools.coverage_redundancy analyze
uv run python -m tools.coverage_redundancy compare OLD/.coverage NEW/.coverage
```

`collect` runs one pytest slice with per-test coverage contexts into `--out` (default
`.pytest_cache/d/redundancy`), under `--label` (default `all`) and `--workers` (default `auto`).
Everything after `--` goes to pytest. Run the suite as several slices, each under 10 minutes, with a
distinct label per slice. `analyze` combines every slice in `--out` and writes `baseline.{json,md}`
and `candidates.{json,md}`. `compare` prints the lines and arcs the old data measured and the new
one does not, and exits 1 on any loss. Run `analyze` on both outputs first to get their `.coverage`.

Only a test's `run` phase counts, and collection-time lines count as covered by everyone.
Skipped, xfailed and failed tests are never nominated. Nominations are independent: deleting one
candidate can un-nominate its twin. Coverage from child processes goes unrecorded, so tests whose
work runs in a subprocess can be over-nominated.
