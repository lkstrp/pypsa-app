# Development

Recipes: the developer loop, packaging, migrations, configuration, the frontend gates.

## Developer loop

`make local` is the loop for assistant and context work. It runs the app in local mode with
`--reload` on SQLite, plus the vite dev server, with no Docker. Open
[`http://localhost:5173`](http://localhost:5173), where vite proxies `/api` to the app on
`127.0.0.1:8000`. Backend edits under `src` restart the app and frontend edits hot-reload. Ctrl-C
stops both.

State lives in the gitignored `.local-data/` (`LOCAL_DATA_DIR=<dir> make local` picks another one),
apart from the compose stack's `data/`. Delete the directory to start from an empty database. The
env surface is the settings whose Mode column in [configuration.md](../configuration.md) reads
`both` or `local`, read from the environment or the root `.env`.

`make dev` is the compose stack (Postgres, Redis, worker, exec host) for server-mode work.

## Pinned trees and packaging

One tree is fetched into the checkout rather than committed, and it is gitignored:
`workflows/pypsa-eur` is the `LukasFrankenQ/pypsa-eur` soft fork (future forks land as
`workflows/<model>`). `pins.toml` lists it. Its entry names the pypsa-eur workflow profile,
whose `repo_url` and `pinned_ref` stay the fork's only pin.

`make deps` (`scripts/fetch_pins.py`) fetches each pin shallowly over https and checks it out
detached at its sha. A path already at its sha is left alone, and a path with local changes is
refused. `--only <path>` limits the run to one tree, and `--reference <path>=<dir>` borrows the
objects of a local clone that already has the sha, so nothing goes over the network.

A change to the fork is its own PR on the fork, followed by one PR here that bumps `pinned_ref`
and edits `pinned_ref` in the model's `model.yaml`. The knowledge registry lives in
`src/knowledge/base` and the wheel and the image carry it as package data; the policy tables come from the `policy` extra.

## Migrations

Until the first stable tag the database keeps one baseline revision and no migration chain.
`make migration` regenerates it from the ORM models: it deletes every revision, autogenerates a fresh
one with the next id, renders boolean server defaults portably as `sa.false()` and batch mode for
SQLite, and proves the result on a throwaway database. Never append a revision.

- A model change ships with a regenerated baseline.
- `downgrade()` raises: the policy is to wipe and recreate.

Boot upgrades a fresh database to head, then refuses when the live schema diverges from the ORM
metadata. A database stamped with any other revision, an older baseline included, refuses to boot:
recreate it, or start with `db_reset_on_drift` to have boot drop and rebuild it. The rest of the app
(HTTP API, settings, CLI, on-disk layout) stays greenfield until the first stable tag.

## Configuration

- `compose/backends.yaml`: the compose stack's compute backends; see [backends.md](../backends.md).
- Tests build settings with `settings_override(mode="server", runs={"sync_interval": 5})` (nested by domain) from `tests/support/settings.py`,
  the one way to get a validated, installed `Settings`. Attribute patches
  (`monkeypatch.setattr(settings, ...)`) are held to the patch allowlist in
  `tests/structure/test_patch_allowlist.py`: no new in-tree target outside its `BOUNDARY` stubs.
- Local mode's env surface is the settings whose Mode column in `docs/configuration.md` is `both` or
  `local`, generated from `FIELD_SCOPES`; any other setting is refused with "`PYPSA_APP_<DOMAIN>_<FIELD>` is a
  `<scope>`-mode setting and PYPSA_APP_MODE=`local`".

A project binds one registry model, `Project.model_id`, chosen at creation (`ProjectCreate.model`:
absent binds `settings.app.default_model`, null binds none) or by the first clone request, whose `workflow`
field takes a registry id or a raw URL (a raw URL binds none). `GET /api/v1/models` and
`GET /api/v1/models/{id}` list the registered models with card metadata and derived counts
(`schemas/models.py::ModelSummary`), and the frontend's `useModels()` feeds the projects page select.
`PYPSA_APP_APP_DEFAULT_MODEL` is validated against the registry at boot.

Workflow profiles load from the knowledge registry: the `workflow` block of
`src/knowledge/base/models/<id>/model.yaml` holds the repo pin and retrieved inputs plus the
result-path templates and specs rules (the key list, the `sectors` vocabulary and the `config_paths`
from a spec key to its config key). Adding a model is a new `models/<id>/` directory with a
`model.yaml`, then `uv run python -m knowledge.schema` to regenerate the schemas; a model card needs
its general twin. Re-anchoring after a fork bump is one line, `workflow.pinned_ref`. A workflow
without a manifest runs with generic bundle checks.

## Package boundaries

`[tool.importlinter]` in `pyproject.toml` (the `lint-imports` hook) lists every import contract.

`src/recordstats` is the one read side of a stored record, standalone like `runner` (`recordstats-standalone`).
`open_record` hands out a reader over a process-cached, lazily initialised set of views (`record_cache_size`
records per process), the typed reads are the only way to ask it for data, and the statistics engine runs on
the same handle. SQL text lives only inside the package, and outside it code imports `from recordstats import ...`,
never a submodule (`recordstats-door`; `tests/structure/test_recordstats_door.py` keeps the door's exports in
step and its import light). The package also owns the statistics vocabulary the agent imports and the read
errors the backend maps to statuses (`RECORDSTATS_STATUS` in `backend/errors.py`). It is meant to publish on its
own: the view layer is a candidate for datarecord's named views, the engine is no pypsa candidate.
`backend/workdir/record.py` is the write-side door (conversion, stamps); nothing else imports datarecord
(`record-doors`). The package's own suite is `tests/recordstats/`, and
`tests/structure/test_recordstats_standalone.py` keeps it free of `pypsa_app` imports.

## Frontend gates

**Design lint.** The design system is enforced by `@shadcn/lint`, an AST-based gate folded into
`npm run lint` (`oxlint --deny-warnings && knip`, run by `make lint`). Its rules and contracts live in
`frontend/app/.oxlintrc.json`, and the local `design/banned-classes` rule
(`frontend/app/lint/banned-classes.ts`) keeps the typographic opinions it cannot express, with
overrides in the same file. Its errors name the offending class and the token or variant to use
instead. Fixtures under `frontend/app/design-lint-fixtures/` lock the config via
`src/test/structure/lint-config.test.ts` (in `make test-frontend`). The gate runs through
oxlint's JS-plugin host; a dedicated `@shadcn/lint`-under-ESLint pass is the documented fallback
if that host ever stops honouring `settings.shadcn`/`contracts`. The same file's `no-restricted-imports` rule enforces the
barrel rule (curated named re-exports, no `export *`; intra-feature imports stay relative; dynamic
`import()` keeps deep paths for code splitting), with overrides for tests and the files that
legitimately lazy-import deep feature paths.

**API types.** Regenerate after backend route or schema changes with `uv run --no-sync pre-commit run dump-openapi --all-files; uv run --no-sync pre-commit run generate-schema-types --all-files`, both enforced by pre-commit. `tools/dump_openapi.py` merges server and local mode into repo-root
`openapi.json` (auth and admin mount when `auth_enabled`, OIDC when `auth_enabled` and
`oidc_enabled`, `projects.local_router` when `is_local`, runs when `runs_enabled`, the agent and settings always); the `generate-schema-types` hook then regenerates `schema.d.ts` from it.

**Typecheck.** Use `npx tsc -b`: a bare `tsc --noEmit` fails on the TS5101 deprecation of `baseUrl` in
the root `tsconfig.json`, which also has `"files": []` and so checks nothing.

**Typed fixtures.** Frontend test fixtures typecheck against `schema.d.ts`: the harness's `route`
(`src/test/query-harness.tsx`) checks two-arg bodies against the matched path's response schema,
so a schema change can surface fixture errors in `tsc -b`. Complete the fixtures (shared bases:
`VERSION`, `ME`, `RUN`, `LIST_META`); an explicit status or function body opts out.
