# console

An OTLP trace console for [pypsa-app](https://github.com/PyPSA/pypsa-app), plus its headless
evals harness. A standalone `uv` project, no dependency on pypsa-app itself: the evals harness
talks to a running pypsa-app instance over its public HTTP API, and the console receives the
app's OTLP/HTTP spans into its own SQLite file.

The `console.evals` package (exposed as `python -m console evals`) drives the assistant through simulated
users: personas of four kinds (someone who wants a concept explained, someone asking how the
app works, someone who brought their own network, someone who wants a study run) play an
interview each against a real session, in parallel, and every interview's dialog, figures,
Project report and metrics are recorded.

## Setup

```bash
uv sync --extra dev
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy console
```

Python >=3.13, pinned in `.python-version`.

## Configuration

All settings are environment variables with the `CONSOLE_` prefix, loaded by `console.config.BenchConfig`.

| Variable | Default | Notes |
|---|---|---|
| `CONSOLE_APP_URL` | `http://localhost:8000` | Base URL of the pypsa-app instance under test |
| `CONSOLE_APP_USER` | unset | Server-mode login only; set all three of user/email/password or none |
| `CONSOLE_APP_EMAIL` | unset | |
| `CONSOLE_APP_PASSWORD` | unset | |
| `CONSOLE_WORKFLOW_URL` | `https://github.com/PyPSA/pypsa-eur` | Workflow repo the harness provisions per project |
| `CONSOLE_WORKFLOW_REF` | unset | Optional ref/branch/tag of the workflow repo |
| `CONSOLE_ASSISTANT_MODEL` | unset | Session model override; unset uses the instance default |
| `CONSOLE_ASSISTANT_BASE_URL` | unset | Sim fallback: the OpenAI-compatible endpoint the sim uses while `CONSOLE_SIM_API_KEY` is unset |
| `CONSOLE_ASSISTANT_API_KEY` | unset | Sim fallback: its key |
| `CONSOLE_ASSISTANT_MODELS` | unset | Sim fallback: comma-separated model ids, the first the default sim model |
| `CONSOLE_ASSISTANT_FROM_DATA_DIR` | `~/.local/share/pypsa-app` | Sim fallback without the three above: the app data dir whose assistant connection is read |
| `CONSOLE_SIM_MODEL` | `claude-sonnet-4-5` | Model driving the simulated user |
| `CONSOLE_SIM_BASE_URL` | `https://api.anthropic.com/v1/` | OpenAI-compatible endpoint for the sim model |
| `CONSOLE_SIM_API_KEY` | unset | API key for the sim endpoint; unset, the batch drives the sim (and the judge) from the assistant's own provider and default model |
| `CONSOLE_JUDGE_MODEL` | unset | The fidelity judge's model on the sim endpoint; unset, the sim model |
| `CONSOLE_RESULTS_DIR` | `<console project>/results` | Where batch outcomes are written (`tools/console/results`, whatever the cwd) - gitignored, never committed |
| `CONSOLE_TURN_TIMEOUT` | `900` | Seconds to wait for one assistant turn |
| `CONSOLE_RUN_TIMEOUT` | `14400` | Seconds to wait for a submitted run to finish |
| `CONSOLE_SIM_TIMEOUT` | `240` | Seconds to wait for one sim-user reply |
| `CONSOLE_WORKFLOW_TIMEOUT` | `600` | Seconds to wait for project workflow clone |
| `CONSOLE_POLL_INTERVAL` | `5` | Seconds between polls (workflow, run, resume) |
| `CONSOLE_MAX_TURNS` | `16` | Cap on interview turns before the harness gives up |
| `CONSOLE_MAX_ORACLE` | `2` | Cap on oracle/run cycles per interview |
| `CONSOLE_TOKEN_CAP` | `4000000` | Cap on consultant input+output tokens per interview |
| `CONSOLE_DATA_DIR` | `~/.console` | Where the console keeps its SQLite file |
| `CONSOLE_HOST` | `127.0.0.1` | Host the receiver/console binds to |
| `CONSOLE_PORT` | `4318` | Port the receiver/console binds to |
| `CONSOLE_RECEIVER_TOKEN` | unset | Set, `POST /v1/traces` requires `Authorization: Bearer <token>`; unset, the receiver is open (the localhost default) |
| `CONSOLE_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Comma-separated proxy addresses uvicorn trusts `X-Forwarded-*` headers from |
| `CONSOLE_RETENTION_DAYS` | unset | The sweep deletes spans older than this many days; unset keeps everything |
| `CONSOLE_SWEEP_INTERVAL_S` | `3600` | Seconds between sweeps (the first runs at startup) |
| `CONSOLE_APP_SERVICE_NAME` | unset | The app's OTEL `service.name`; set, the sweep deletes that service's sessions the admin list no longer holds |
| `CONSOLE_APP_REPO` | the repo root | The pypsa-app checkout the console reads network pins and landing tiles from |
| `CONSOLE_APP_BOOT_TIMEOUT` | `180` | Seconds a network upload retries while the app's task backend is still starting |

Auth (`app_user`/`app_email`/`app_password`) is all-or-nothing: a partial set raises at load.

### Cost

The app's ledger supplies the assistant's and the run's compute cost; the console reads
those amounts from the session view and the run status and prices none of it itself. Set the
assistant model prices and the backend core-hour rate in the app's billing settings
(`PYPSA_APP_BILLING_*`). You set the sim and judge token rates on the console's Triggers page
(Settings): one row per configured sim and judge model (one row when they are the same model),
four rates each, in EUR per million tokens. The batch records what was charged on its
manifest, so there is no what-if override.

- `CONSOLE_CORE_HOUR_EUR` is gone: compute cost is the app's ledger amount, priced by the
  backend's core-hour rate in the app's billing settings.
- A resource with a zero price (a model, or a backend core-hour rate) makes the EUR cap inert
  for it and appears in the digest's unpriced line.
- The console refuses a batch against an instance whose billing currency is not EUR.
- With gating on, the console account's wallet needs its hard limit off, or a monthly credit
  sized for the schedules; otherwise the app refuses a batch as `budget` without a named cause.

## Feedback route

`POST /api/feedback` takes user reports from the app. It is public: no cookie or SSO.
The proxy bypass is exactly this one route; inbox reads and writes live under `/api/inbox`, which stays behind SSO.

- **Request:** JSON body, `Content-Type: application/json`.
- **Token:** `Authorization: Bearer <receiver token>` is optional.
  A bearer that matches `CONSOLE_RECEIVER_TOKEN` stores the report `trusted`; no header stores it untrusted.
  Any other bearer is a 401, including any bearer when `CONSOLE_RECEIVER_TOKEN` is unset (no right token exists then).
- **Body:**
  - `kind`: `bug`, `idea` or `other`.
  - `comment`: 1 to 4000 characters.
  - `contact`: optional, up to 128 characters.
  - `context`: `service_name`, `mode` (`local` or `server`), `app_version`, `route`, `user_agent`, `session_id` (UUID or null), `user_hash` (32 hex characters or null).
  - `diagnostics`: optional object with `client_errors` and `client_warnings` (each a list of `{at, kind, message}`, at most 50), `environment` (null or `{viewport, webgl, theme, project_id, network_id, map, recent_routes}`, see `ClientEnvironment` in `console/schemas.py`), `api_failures` (list of `{at, method, path, status, request_id}`, at most 50) and `snapshot` (the conversation object the app builds, or null).
  - `images`: 0 to 3 entries of `{name, media_type, data}`; `media_type` is `image/png` or `image/jpeg`, `data` is base64, each decoded image at most 2 MB, and the bytes must match the media type.
- **Responses:**
  - `201 {"id": "<uuid4 hex>"}`.
  - `401` for a wrong bearer.
  - `413` when the whole body exceeds 8 MB or an image exceeds 2 MB. Three 2 MB images base64-encode to about 8 MB, so the body cap can win before the image cap.
  - `422` on a shape error, a non-JSON content type, undecodable base64 or image bytes that do not match `media_type`.
  - `429` with `Retry-After` (seconds) when an untrusted report hits the per-IP limit of 10 reports per hour (sliding window).
- **Rate limit:** applies to untrusted reports only; bearer-authenticated relays are exempt, since a hosted instance sends all its users' reports from one IP and limits them itself.
  Keyed on the client IP from `request.client.host`, which uvicorn resolves from `X-Forwarded-For` (`forwarded_allow_ips`); the route never parses the header.
  It is checked before the body is read, and only a 201 uses up a slot.
- **Retention:** the span sweeper never deletes reports; the operator deletes them from the inbox.
- There is no CORS middleware.

## Deployment

`python -m console serve` can run as a shared console (for example the console at `console.pypsalabs.org`)
next to a pypsa-app instance.

**Environment.** Set `CONSOLE_HOST`/`CONSOLE_PORT` to the address the proxy reaches,
`CONSOLE_APP_URL` to the app, `CONSOLE_DATA_DIR` to persistent storage, and
`CONSOLE_RECEIVER_TOKEN` (below). The settings table lists the rest.

**Upgrading from the testbench.** The `TESTBENCH_*` variables are now `CONSOLE_*` with the same
suffix (`TESTBENCH_RECEIVER_TOKEN` becomes `CONSOLE_RECEIVER_TOKEN`). The console refuses to start
while any `TESTBENCH_*` variable is set and names the replacement for each. The default
locations moved too: the data dir from `~/.testbench` to `~/.console` and the results from
`tools/testbench/results` to `tools/console/results`. Nothing is migrated, so move both before the
first `python -m console serve` to keep the past spans, triggers, settings, feedback and batches:
`mv ~/.testbench ~/.console` and `mv tools/testbench/results tools/console/results`.

**Image.** Pull `ghcr.io/lukas-develops/pypsa-app-console` (tagged per branch, sha and release like
the app image), or build from `tools/console` (the root `.dockerignore` excludes `tools/`):
`docker build -t console tools/console`. Run it with a volume on `/data`. The image holds
only the console and its Python environment. It sets `CONSOLE_DATA_DIR=/data`, `CONSOLE_RESULTS_DIR=/data/results`
and `CONSOLE_HOST=0.0.0.0`, and serves on port 4318.

**Reverse proxy.** The console has no login of its own, so serve it under two hostnames. A public
hostname (for example `feedback.pypsa.org`) forwards only `POST /v1/traces` and `POST /api/feedback`
and refuses everything else: apps cannot sign in, so the bearer token gates the receiver and the
feedback route instead. The console hostname (for example `console.pypsalabs.org`) keeps `/`,
`/api/*` and `/healthz` behind the SSO or access layer. Point the proxy's health check at
`/healthz`, which answers 200 while the span store works and 503 otherwise. Add the proxy's address to
`CONSOLE_FORWARDED_ALLOW_IPS` so `X-Forwarded-*` headers are trusted.

**Receiver token.** Set `CONSOLE_RECEIVER_TOKEN` to a long random value and give the app the
same value through the standard OTLP header (see the app-side settings below). Without a token the
receiver accepts any POST.

**App account.** Set `CONSOLE_APP_USER`, `CONSOLE_APP_EMAIL` and `CONSOLE_APP_PASSWORD` to an
admin service account. The session list then merges the app's admin list (every user's sessions)
with span-derived rows, so a real user's session shows with its hashed owner and project while its
messages stay only in spans. Without admin rights the console falls back to the account's own
sessions.

**Retention and the deletion sweep.** A sweep runs at startup and every `CONSOLE_SWEEP_INTERVAL_S`.
With `CONSOLE_RETENTION_DAYS` set it deletes spans older than that many days. Batch and interview
evidence is kept, as eval data. With `CONSOLE_APP_SERVICE_NAME` set it also deletes the sessions
of that OTEL `service.name` that are no longer in the app's admin list, so a session deleted in the
app disappears from the console on the next sweep. It never touches sessions from other service
names, and deletes nothing when the admin list is unavailable (no admin rights, or the app is
down). Unset, no session is deleted for being gone from the app.

**App-side settings.** On the app instance set `PYPSA_APP_INFRA_TELEMETRY_LEVEL` (`off` by default; `metadata` or
`content`), `PYPSA_APP_INFRA_TELEMETRY_SALT` (required for either, a distinct secret per instance),
`OTEL_EXPORTER_OTLP_ENDPOINT` to the public hostname,
`OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20<token>` and `PYPSA_APP_INFRA_FEEDBACK_SINK` to the public
hostname's `/api/feedback` URL. Set `OTEL_SERVICE_NAME` to the value
of `CONSOLE_APP_SERVICE_NAME`. `content` is for an instance whose users have been told; what each
level sends is in `docs/assistant.md`.

## What the target instance needs

- An assistant model configured (server mode: env-level model config; local mode: instance default).
- The assistant's knowledge base reachable (fetched in place on first tool use).
- `pixi` available in the snakedispatch/local-run container, so a run can execute `--until results`.
- Auth on (server mode) or off (local mode) - the harness works against either, unchanged.

The harness never touches the target's filesystem or database: HTTP only, cookie login in
server mode, no auth header in local mode. Sessions and projects it creates are evidence and
are never deleted by the harness.

## CLI

```bash
uv run python -m console evals list [--kind K,...]             # one line per packaged persona
uv run python -m console evals run [--kind K,...] [--only KEY,...] [--n N] [--until bundle|results]
                        [--workers 4] [--study-workers 1] [--base-url URL]
                        [--project-id UUID]
                        [--seed SEED] [--batch ID] [--results DIR]
uv run python -m console serve [--host HOST] [--port PORT]      # run the console alone
```

### Console

`python -m console serve` starts the console alone: an OTLP/HTTP receiver plus its read API, listening on
`CONSOLE_HOST`/`CONSOLE_PORT` (default `127.0.0.1:4318`). Point an already-running app at it with
`OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` (or the flagged host/port).

| Variable | Default | Notes |
|---|---|---|
| `CONSOLE_DATA_DIR` | `~/.console` | Where the console keeps its SQLite file |
| `CONSOLE_HOST` | `127.0.0.1` | Host the receiver/console binds to |
| `CONSOLE_PORT` | `4318` | Port the receiver/console binds to |

### API routes

All routes sit under the console's own base URL:

- `POST /v1/traces` - the OTLP/HTTP trace export endpoint apps send spans to.
- `GET /healthz` - liveness.
- `GET /api/sessions` - the merged session list (`?batch=`, `?status=` filters).
- `POST /api/sessions` - create a session in the app.
- `GET /api/sessions/{session_id}` - one session's detail.
- `GET /api/sessions/{session_id}/messages` - its messages.
- `GET /api/sessions/{session_id}/artifacts` - its artifacts.
- `GET /api/sessions/{session_id}/runs` - its runs.
- `GET /api/sessions/{session_id}/figures` - its figures.
- `POST /api/sessions/{session_id}/compose` - post a user message.
- `POST /api/sessions/{session_id}/sim-reply` - let the sim draft and post the next user line.
- `GET /api/sessions/{session_id}/turns` - a session's turns.
- `GET /api/sessions/{session_id}/turns/{message_id}/spans` - a turn's span tree.
- `GET /api/sessions/{session_id}/turns/{message_id}/prompt` - a turn's `PromptDocument`.
- `GET /api/sessions/{session_id}/live` - an SSE stream of a session's spans as they arrive.
- `GET /api/spans/{span_id}` - one span's detail.
- `GET /api/prompt-diff?a=&b=` - the diff between two `<session_id>/<message_id>` refs' prompts.
- `GET /api/projects`, `GET /api/models`, `GET /api/personas` - the app's projects and models, and the packaged personas.
- `GET /api/triggers`, `POST /api/triggers`, `PUT /api/triggers/{trigger_id}`, `DELETE /api/triggers/{trigger_id}`, `POST /api/triggers/{trigger_id}/run` - schedules.
- `GET /api/batches`, `GET /api/batches/{batch}/branches`, `POST /api/batches/{batch}/cancel` - batches.
- `GET /api/settings`, `PUT /api/settings` - the console's settings.
- `POST /api/feedback` - user reports (public); `GET /api/inbox`, `GET|PATCH|DELETE /api/inbox/{feedback_id}`, `GET /api/inbox/{feedback_id}/images/{index}` - the inbox.

### Evals

`python -m console evals list` prints the packaged persona pool, one line per persona: `kind`, `key`,
`topic`, `country` (`-` when a kind has none), and `scripted` (a followup-authored late stage)
or `-`. `--kind` narrows it.

#### Personas

One YAML file per kind under `console/evals/personas/`, read in kind order:

| Kind | Who | Setup | Tile | Turn cap |
|---|---|---|---|---|
| `concept` | wants an energy-system idea explained | a fresh project | `playground` | 6 |
| `app` | a new user asking how the app works | a fresh project | none | 6 |
| `network` | brought a PyPSA network (`network:`, a path under the app repo), wants it read | the file uploaded before the first turn | `import-network` | 10 |
| `study` | wants a study built and run (the original interview candidates) | the workflow cloned | the topic | `CONSOLE_MAX_TURNS` |

Every persona has a `situation`, an `opener`, `hidden_details` it reveals only when asked and
a `goal` the sim and the fidelity judge work from; `must_not` lists tools the assistant should not call, as
`tool:<name>[:<args substring>]` entries the metrics check (`tool:load_skill:study` flags a
concept chat that loaded the study skill); any other entry is read by nothing. `seeded: true`
makes the opener quote the landing tile's sentence (what a user who clicked the tile sends; a
study template draws it per variant), `max_turns` sets the cap. A study persona keeps its `topic`,
`country` and optional `followup`; the others need a `slug`. The sim's instructions come from
one template per kind (`console/evals/sim.py`); every kind ends its interview with the single
word DONE, a study also says CONFIRMED to the plan.

A persona also carries `tier: regression | capability` (default `capability`; promoting a case
is a one-line edit) and an `expect` block of outcomes read back through the app's API after the
interview: `stage` (`scoping`, `bundle`, `run`, `results`), `report`, `charts`, `max_charts`,
`bundle_verdict`, `run_submitted` and `hidden_asked`, plus the `must_not` rules above. A case
passes when every expectation holds; an expectation `--until bundle` makes unreachable is
`skipped`, and `hidden_asked` without fidelity data is `unknown`, which fails the case.

#### Branches

A `study` persona may declare `branches`: decision points where the driver forks the session
once per answer (the app's own variation on a path stays a trial, covered by pass^k). A point
is `ask:<question key>`, `plan` or `closure`, and each is declared at most once. `answers` is a
list of strings (or `{value, id, expect}` entries), or `all` on an `ask:` or `closure` point:
every option of the card, or every closure (`scripted` only when `followup` is set). A `plan`
answer is `confirm` or free text, a closure answer a closure name. An answer's `id` (default: a
slug of the value, at most 24 characters) names its segment of the leaf path, and its `expect`
fields apply over the persona's `expect` for the leaves below it. `branch_budget` (at least 1,
required with `branches`) caps the leaf interviews and is split evenly down the tree, the
remainder to the first answers; an answer left with no share is cut. A fork point's shared
prefix is charged to its first forked leaf only, so leaf costs and the batch caps count it once,
and a leaf that would start after a batch cap is crossed ends as `budget`.

```yaml
- kind: study
  topic: capacity-expansion
  country: DE
  # ...
  branch_budget: 4
  branches:
    - point: ask:horizon
      answers: all
    - point: plan
      answers:
        - confirm
        - {value: "use hourly resolution", id: hourly, expect: {stage: run}}
```

A leaf's interview is named `<interview name>+<answer ids>` and its case `<key>+<answer ids>`.

#### `python -m console evals run`

Drives a batch of simulated interviews, chat kinds and studies alike:

- `--kind` restricts to a comma-separated list of kinds; `--only` to persona keys, names
  (`concept-merit-order`) or topics; an unknown entry is a config error (exit 2). `--n` caps
  the count, in file order.
- `--until bundle` (the default) stops each study once its bundle is submitted, without
  waiting for a run verdict; `--until results` runs it through to the verdict and the open
  stage (a pypsa-eur run per study, ~45 minutes each on a laptop).
- `--workers` bounds the concurrent chat interviews, `--study-workers` the concurrent
  studies; every interview shares one `AppClient` and one `SimUser`.
- `--project-id` points every interview at one existing project, skipping per-interview
  project and workflow creation (used for a workflow cloned out of band).
- `--batch` names the batch (and its results directory); default `%Y%m%d-%H%M%S` (UTC).
- `--seed` overrides the batch id in the per-interview seed string only - the results
  directory still uses `--batch` (or the timestamp), so a replay under a fresh batch id can
  still draw the same study closures as an earlier one. Default: the batch id itself,
  matching zygon's convention (see "Porting notes" below).
- `--trials N` runs each persona N times; the trial index is part of the trial key, so repeats
  stay separate trials and give pass^k.
- `--reuse` skips a trial already recorded under the same key (persona, pins, trial
  index) within `--reuse-days` (default `CONSOLE_REUSE_WINDOW_DAYS`, 7), unless it was
  `infra`; the interview is recorded as reused.
- `--results` overrides `CONSOLE_RESULTS_DIR` for this invocation.

Exit code: `0` when no regression-tier trial failed its expectations (`passed is False`; so
`0` until a persona is promoted), `1` otherwise, `2` on a config
error (bad `--only` entry, invalid `BenchConfig` env).

### Results layout

The directory holds evidence files only. Which interviews belong to a batch, and their
status, expectation results and judge verdicts, live in the SQLite store (`config.db_path`).

```
results/<batch>/
├── manifest.json     # the batch: args, kinds, the pinned app commit and models
├── summary.json      # the batch roll-up, see below
├── digest.md         # per-tier pass rates (90% bootstrap interval), pass^k, sim-error and
│                     # infra counts, cost per pass, a per-case table, under a character budget
└── <name>/
    ├── outcome.json  # this interview's Outcome, metrics included, see below
    ├── dialog.txt    # the full user/consultant dialog, plain text
    ├── dialog.jsonl  # one TurnRecord per assistant turn: user text, reply, tool calls
    │                 # (with agent and parent), chart count, tokens, seconds
    ├── driver.log    # timestamped driver log lines for this interview
    ├── project_report.md  # every report the session's messages link, one `## <name>`
    │                      # section each; absent when none was linked
    ├── artifacts/    # specs.yaml, bundle.yaml - the study's, whichever are set
    ├── figures/      # one <entry>/{figure,meta}.json per chart part (chart-<n>)
    │                 # and per resolved chart-ref board figure; meta is {kind, title}
    ├── persona.json  # the persona as it ran
```

`<name>` is `<batch>-<persona name>`: `<kind>-<key>` for a chat kind,
`<key>-<country, lowercase>` for a study - the same name the interview's session and its
`eval-<name>` project are created under, so the app's project list reads as the batch index.

### Outcome schema (`outcome.json`)

One `console.evals.outcome.Outcome` per interview:

| Field | Meaning |
|---|---|
| `name`, `batch`, `kind`, `key`, `topic`, `country`, `tile` | Identity - `key` is the persona's slug (a study's topic when it has none), `tile` the landing tile the session opened from |
| `assistant_model` | The session's model, if the instance reports a non-default one |
| `session_id`, `project_id`, `report_ids` | The session and project this interview ran in, and the reports its messages linked |
| `status` | See "Status vocabulary" below |
| `error` | The exception repr when `status` is `infra`, else `null` |
| `turns_used` | User turns sent (a resume's own reply is not a turn) |
| `bundle_produced` | Study: whether a `submit_bundle` tool call ever dispatched a run |
| `runs` | Study: one `RunRecord` per oracle run: id, terminal run status, parsed verdict, wall time |
| `charts` | `chart` and `chart-ref` parts produced over the interview |
| `checks` | Study: one `StudySnapshot` (stage, bundle review findings, `dry_run_ok`, `review_current`; or `null`) per stage - `scoping`, `pre-bundle`, `post-oracle` |
| `closure` | Study: the late-stage persona drawn: `satisfied`, `explore`, `rerun-replace`, `rerun-compare`, `scripted`; `satisfied` for every other kind |
| `post_result_turns` | Study: user turns sent after a pass verdict's results were presented |
| `wall_seconds` | Wall-clock time for the whole interview |
| `tokens`, `sim_tokens` | Consultant and sim token totals |
| `metrics` | `Metrics`: turns to DONE, whether the cap was hit, tool calls by name and by agent, tool errors, errored turns, charts, chart lines in the Project report, `must_not` tool-rule hits, reply length, tokens - everything countable without a model |

### Summary schema (`summary.json`)

One `console.evals.outcome.Summary` per batch:

| Field | Meaning |
|---|---|
| `batch` | The batch id |
| `interviews` | `name -> status` for every interview in the batch |
| `counts` | `status -> count` |
| `tokens`, `sim_tokens` | Consultant and sim token totals, summed over the batch |
| `tiers` | `tier -> {passed, failed, sim_error, infra}`; `sim-error` and `infra` stay out of passed and failed |
| `rows` | One `InterviewRow` per interview: kind, tier, pass and reuse, status, turns, wall, tokens, project/session/report ids, figure counts, must-not hits |

### Status vocabulary

| Status | Meaning |
|---|---|
| `complete` | The interview reached its terminal sentinel: the sim said DONE (a study: after results were presented, or at `--until bundle` once a bundle was submitted) |
| `stalled` | Study: the oracle attempt cap was exceeded, or a post-oracle gate never resolved |
| `budget` | The consultant+sim token cap (`CONSOLE_TOKEN_CAP`) was exceeded |
| `max-turns` | The kind's turn cap (`CONSOLE_MAX_TURNS` for a study) was reached with no terminal sentinel seen |
| `infra` | An unexpected error - a turn errored twice, a timeout, an upload that failed, or any other exception; see `error` |

### Porting notes

Ported from zygon's `evals/interviews/run.py` (the loop, closure assignment, outcome
shape) and `user_sim.py` (persona template, closure blocks). What changed:

- **The oracle is the runs pipeline**, not a shelled `bin/harness oracle` subprocess - the
  settle event that resumes the chat after a `submit_bundle` dispatch carries the `run-ref`
  part naming the run (the dispatching turn itself carries none), and the run's terminal
  status and verdict are read back over the API instead of parsed from a JSON blob on disk.
- **No gate or nudge loop.** zygon's driver ran the report/tracker contract checkers itself
  and fed FAIL lines back into the conversation as nudges; this harness measures only - it
  calls the same `artifacts/check` endpoint but records the verdict in `checks`, never
  coaches the consultant with it.
- **The sim opens the conversation.** zygon's consultant backend owned the first turn (a
  slash command's opening prompt); here the sim sends the first message, since the app has
  no such backend-owned opener.
- **`DONE` replaces `SESSION COMPLETE`.** The sim's own sentinel for "I have what I need",
  since there is no consultant-side sentinel parser to match against.
- **The verdict comes from the resume message**, not a driver-parsed `ORACLE RESULT:` line -
  the app's `event`-role message text is matched against `Bundle verdict: <verdict>`
  directly, since the driver never shells the oracle itself.

Not ported at all: `backends.py` CLI transports, `SESSION ABANDONED` (no consultant
sentinel exists to abandon), cost caps and the `OraclePane` TTY (nothing here shells a
metered subprocess), and `user_data` candidates (no chat-file hand-off exists).

## Frontend

A Vite + React + TypeScript console, in `frontend/`, that builds to `console/static/` and is
served by `python -m console serve` (the app's static mount picks it up once `index.html` exists there).
Ported conventions and dependency majors from pypsa-app's own frontend - React 19, Vite 8,
Tailwind 4, `@base-ui/react`, TanStack Query 5, react-router 8, openapi-fetch, oxlint - but a
separate `npm` project, no dependency on pypsa-app's frontend package.

```bash
cd frontend
npm install                 # or `npm ci` from the committed lockfile
npm run dev                 # dev server at :5173, proxying /api and /v1 to the console at :4318
npm run build                # tsc -b && vitest run && vite build, output to ../console/static
npm run lint                  # oxlint --deny-warnings
npm run test                  # vitest only
```

Run `python -m console serve` pointed at the built `console/static/` to see the console at
its own root.

### Console walkthrough

- **Sessions** (`/`) - the merged session list (`GET /api/sessions`), with a batch filter and a
  "New session" dialog. The dialog picks a project and model, then an opener: type text
  directly, or pick a packaged persona whose `opener` line seeds the conversation.
- **Session** (`/sessions/{id}`) - the header (live chip, model, batch), the turn timeline down
  the left rail, and a tab strip: **Trace** (the turn's span tree and one span's full detail -
  system instructions, tool definitions, messages), **Prompt** (the reconstructed first model
  request, diffable against another turn's), **Chat** (the conversation as the app's own
  frontend would render it), **Artifacts** (specs/bundle content plus the three
  referee stage verdicts), and **Runs & figures** (anything a turn kicked off). The live chip
  goes green once the session's SSE span stream (`GET /api/sessions/{id}/live`) is open, and the
  timeline/trace tab re-fetch without a refresh as spans arrive.
- **Composer** - pinned under the tab strip: a textarea plus "Send as user" posts free text to
  `POST /api/sessions/{id}/compose`; "Let the sim answer" (beside a persona picker) posts to
  `POST /api/sessions/{id}/sim-reply`, which drafts the next user line from the conversation so
  far and sends it the same way. Both are SSE responses the composer reads by hand (`readSse` in
  `lib/sse.ts` - `EventSource` can't POST): the composer disables for the stream's duration, a
  sim reply's drafted text appears in the (disabled) textarea while its turn streams, and the
  turn/messages/artifacts/runs/figures queries are invalidated once the stream ends.

**The opener flow**: "New session" never sends the opener to `POST /api/sessions` - it rides
along as router state on the navigation to `/sessions/{id}` (`{ kind: "text", text }` or
`{ kind: "persona", key }`). The session page hands that state to the composer, which
auto-sends it exactly once on mount (typed text composes, a persona hands off to the sim) and
then clears the router state, so refreshing the session page never resends it.

A sim hand-off (both the composer's "Let the sim answer" and a persona opener) needs
`CONSOLE_SIM_API_KEY` set on the console process; without it, `sim-reply` answers 409 naming the
variable.

### Regenerating the API types

This covers the console's own types. The app's `frontend/app/src/lib/api/schema.d.ts` comes
from `make api-types` at the repo root.

`frontend/src/lib/api/schema.d.ts` is generated from console's OpenAPI schema and committed.
Regenerate it after any route or schema change in `console/api.py` / `console/schemas.py`:

```bash
uv run python scripts/dump_openapi.py   # writes repo-root openapi.json

# openapi-typescript needs the classic TypeScript compiler API, which the
# published typescript@7 (frontend's own pin, the native compiler) does not
# have - run it with an isolated toolchain instead of frontend's own
# node_modules, from any directory:
npx -y -p typescript@5.9 -p openapi-typescript@7 \
  openapi-typescript openapi.json -o frontend/src/lib/api/schema.d.ts
```

Commit both `openapi.json` and the regenerated `schema.d.ts` together.
