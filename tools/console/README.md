# console

An OTLP trace console for [pypsa-app](https://github.com/PyPSA/pypsa-app), plus its headless
evals harness. A standalone `uv` project, no dependency on pypsa-app itself: the evals harness
talks to a running pypsa-app instance over its public HTTP API, and the console receives the
app's OTLP/HTTP spans into its own SQLite file.

The `console.evals` package (run by the console as a batch worker) drives the assistant through simulated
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
uv run ty check
```

Python >=3.13, pinned in `.python-version`.

## Configuration

All settings are environment variables with the `CONSOLE_` prefix, loaded by `console.config.ConsoleConfig`.

| Variable | Default | Notes |
|---|---|---|
| `CONSOLE_APP_URL` | `http://localhost:8000` | Base URL of the pypsa-app instance under test |
| `CONSOLE_APP_USER` | unset | Server-mode login only; set all three of user/email/password or none |
| `CONSOLE_APP_EMAIL` | unset | |
| `CONSOLE_APP_PASSWORD` | unset | At least 15 characters when the console creates the first admin; an existing account signs in with any length |
| `CONSOLE_APP_TOKEN` | unset | Local mode only: the token of the running app, the content of `token` in its data folder (`$(cat ~/.local/share/pypsa-app/token)`). Each start of the app makes a new one |
| `CONSOLE_NODE_MODELS` | unset | JSON map of node id to catalogue model id (`{"chat": "model-id"}`), sent as the session's `model_overrides`; unset nodes use the instance's own model |
| `CONSOLE_ASSISTANT_BASE_URL` | unset | Sim fallback: the OpenAI-compatible endpoint the sim uses while `CONSOLE_SIM_API_KEY` is unset |
| `CONSOLE_ASSISTANT_API_KEY` | unset | Sim fallback: its key |
| `CONSOLE_ASSISTANT_MODELS` | unset | Sim fallback: comma-separated model ids, the first the default sim model |
| `CONSOLE_ASSISTANT_FROM_DATA_DIR` | `~/.local/share/pypsa-app` | Sim fallback without the three above: the app data dir whose assistant connection is read |
| `CONSOLE_SIM_MODEL` | `claude-sonnet-4-5` | Model driving the simulated user |
| `CONSOLE_SIM_BASE_URL` | `https://api.anthropic.com/v1/` | OpenAI-compatible endpoint for the sim model |
| `CONSOLE_SIM_API_KEY` | unset | API key for the sim endpoint; unset, the batch drives the sim (and the judge) from the assistant's own provider and default model |
| `CONSOLE_JUDGE_MODEL` | unset | The fidelity judge's model on the sim endpoint; unset, the sim model |
| `CONSOLE_TURN_TIMEOUT` | `900` | Seconds to wait for one assistant turn |
| `CONSOLE_RUN_TIMEOUT` | `14400` | Seconds to wait for a submitted run to finish |
| `CONSOLE_SIM_TIMEOUT` | `240` | Seconds to wait for one sim-user reply |
| `CONSOLE_WORKFLOW_TIMEOUT` | `600` | Seconds to wait for an uploaded network to become ready |
| `CONSOLE_POLL_INTERVAL` | `5` | Seconds between polls (workflow, run, resume) |
| `CONSOLE_MAX_TURNS` | `16` | Cap on interview turns before the harness gives up |
| `CONSOLE_MAX_ORACLE` | `2` | Cap on oracle/run cycles per interview |
| `CONSOLE_TOKEN_CAP` | `4000000` | Cap on consultant input+output tokens per interview |
| `CONSOLE_DATA_DIR` | `~/.pypsa-app-console` | Where the console keeps its SQLite file |
| `CONSOLE_HOST` | `127.0.0.1` | Host the receiver/console binds to |
| `CONSOLE_PORT` | `4318` | Port the receiver/console binds to |
| `CONSOLE_RECEIVER_TOKEN` | unset | Set, `POST /v1/traces` requires `Authorization: Bearer <token>`; unset, the receiver is open (the localhost default). An empty or blank value makes the console refuse to start |
| `CONSOLE_BEHIND_PROXY` | `false` | Must be `true` to bind a non-loopback `CONSOLE_HOST`, as a statement that a proxy guards the address; otherwise `python -m console` refuses to start |
| `CONSOLE_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Comma-separated proxy addresses uvicorn trusts `X-Forwarded-*` headers from |
| `CONSOLE_SWEEP_INTERVAL_S` | `3600` | Seconds between sweeps (the first runs at startup) |
| `CONSOLE_APP_REPO` | the repo root | The pypsa-app checkout the console reads network pins and persona network files from |
| `CONSOLE_APP_BOOT_TIMEOUT` | `180` | Seconds a network upload retries while the app's task backend is still starting |

Auth (`app_user`/`app_email`/`app_password`) is all-or-nothing: a partial set raises at load.

### Cost

The app's ledger supplies the assistant's and the run's compute cost; the console reads
those amounts from the session view and the run status and prices none of it itself. Set the
assistant model prices and the backend core-hour rate in the app's billing settings
(`PYPSA_APP_BILLING_*`). You set the sim and judge token rates on the console's Settings page
(`/settings`): one row per configured sim and judge model (one row when they are the same model),
four rates each, in EUR per million tokens. The batch records what was charged on its
manifest, so there is no what-if override. The same page has a row for each model the stored
sessions' spans request: a session record's cost prices its spans' tokens at those rates, and
stays empty while any of its models has none.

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
  - `origin`: optional, `dialog` or `assistant` (a report the assistant drafted).
  - `context`: `service_name`, `mode` (`local` or `server`), `app_version`, `route`, `user_agent`, `session_id` (UUID or null), `user_hash` (32 hex characters or null), `reporter` (an email or null, kept only on trusted reports).
  - `diagnostics`: optional object with `client_errors` and `client_warnings` (each a list of `{at, kind, message}`, at most 50), `environment` (null or `{viewport, webgl, theme, project_id, network_id, map, recent_routes}`, see `ClientEnvironment` in `console/store/reports.py`), `api_failures` (list of `{at, method, path, status, request_id}`, at most 50), `snapshot` (the conversation object the app builds, or null) and `assistant` (null or `{message_id, tool_calls}`, each tool call `{name, args, error}` with `args` serialized JSON and `error` text or null).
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

`python -m console` can run as a shared console (for example the console at `console.pypsalabs.org`)
next to a pypsa-app instance.

**Environment.** Set `CONSOLE_HOST`/`CONSOLE_PORT` to the address the proxy reaches,
`CONSOLE_APP_URL` to the app, `CONSOLE_DATA_DIR` to persistent storage, and
`CONSOLE_RECEIVER_TOKEN` (below). The settings table lists the rest.

**Fail closed.** The console has no login of its own, so it refuses to bind any host but
`localhost` or a loopback IP unless `CONSOLE_BEHIND_PROXY=true` says a proxy guards the address.
Otherwise `python -m console` prints `refusing to bind <host>: set CONSOLE_BEHIND_PROXY=true when a
proxy guards this address` and exits 2 before serving. The image binds `0.0.0.0` but does not set
the flag; the deployment does.

**Image.** Pull `ghcr.io/lukas-develops/pypsa-app-console` (tagged per branch, sha and release like
the app image), or build from the repo root, which the console image needs for the app's UI primitives:
`docker build -f tools/console/Dockerfile -t console .`. Run it with a volume on `/data`. The image holds
only the console and its Python environment. It sets `CONSOLE_DATA_DIR=/data`
and `CONSOLE_HOST=0.0.0.0`, and serves on port 4318.

**Reverse proxy.** The console has no login of its own, so serve it under two hostnames. A public
hostname (for example `feedback.pypsa.org`) forwards only `POST /v1/traces` and `POST /api/feedback`
and refuses everything else: apps cannot sign in, so the bearer token gates the receiver and the
feedback route instead. The console hostname (for example `console.pypsalabs.org`) keeps `/`,
`/api/*` and `/healthz` behind the SSO or access layer. Point the proxy's health check at
`/healthz`, which answers 200 while the span store works and 503 otherwise. Add the proxy's address to
`CONSOLE_FORWARDED_ALLOW_IPS` so `X-Forwarded-*` headers are trusted.

**Receiver token.** Set `CONSOLE_RECEIVER_TOKEN` to a long random value and give the app the
same value twice: through the standard OTLP header and through `PYPSA_APP_INFRA_FEEDBACK_SINK_TOKEN`
(see the app-side settings below). Without a token the receiver accepts any POST. An empty or blank
value makes the console refuse to start.

**App account.** Set `CONSOLE_APP_USER`, `CONSOLE_APP_EMAIL` and `CONSOLE_APP_PASSWORD` to an
admin service account. The console reads each session's app view through it (its name, and whether
the console can post into it) and uses it for the sweep. The session list itself comes from spans
alone, so a real user's session shows with its hashed owner while its messages stay only in spans.
Without admin rights the console can only act on the account's own sessions.

**Retention and the deletion sweep.** A sweep runs at startup and every `CONSOLE_SWEEP_INTERVAL_S`
and reads the retention days from the Settings page each pass. A console without a saved setting
deletes after 90 days. An empty field saved on the Settings page keeps everything. A save stores the
whole form, so an empty field counts as chosen even when somebody only edited prices. A
`PUT /api/settings` that omits `retention_days` leaves the stored choice alone.

The sweep deletes for good:

- spans, and the session records that hold text from them;
- the expired eval sessions and projects on the app, when the app account has admin rights (without
  them it logs a warning and deletes nothing there). A failed deletion is tried again on the next pass.

Batch, trial and outcome rows and feedback reports are never swept.

**App-side settings.** On the app instance set `PYPSA_APP_INFRA_TELEMETRY_LEVEL` (`off` by default; `metadata` or
`content`), `PYPSA_APP_INFRA_TELEMETRY_SALT` (required for either, a distinct secret per instance),
`OTEL_EXPORTER_OTLP_ENDPOINT` to the public hostname,
`OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20<token>`, `PYPSA_APP_INFRA_FEEDBACK_SINK_TOKEN=<token>` and
`PYPSA_APP_INFRA_FEEDBACK_SINK` to the public hostname's `/api/feedback` URL. Without the sink token the console
stores the app's feedback as untrusted and rate-limits it. `content` is for an instance whose users have been told; what each
level sends is in `docs/assistant.md`.

## What the target instance needs

- An assistant model configured (server mode: env-level model config; local mode: instance default).
- The assistant's knowledge base reachable (fetched in place on first tool use).
- `pixi` available in the snakedispatch/local-run container, so a batch with `until results` can run.
- Auth on (server mode, with the app account above) or local mode with `CONSOLE_APP_TOKEN` set to the
  app's token. A restarted app has a new token, so restart the console with it.
- For `study` personas, a server-mode app with the default model's workflow template published. A
  project created in local mode has no workflow source, so a study there ends as `infra` before
  its first turn.

The harness never touches the target's filesystem or database: HTTP only, cookie login in
server mode, a bearer token in local mode. Sessions and projects it creates are kept until the
sweep deletes them after the retention days (90 by default), which needs an app account with admin
rights.

## CLI

```bash
uv run python -m console [--host HOST] [--port PORT]      # run the console
```

### Console

`python -m console` starts the console alone: an OTLP/HTTP receiver plus its read API, listening on
`CONSOLE_HOST`/`CONSOLE_PORT` (default `127.0.0.1:4318`). Point an already-running app at it with
`OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` (or the flagged host/port).

| Variable | Default | Notes |
|---|---|---|
| `CONSOLE_DATA_DIR` | `~/.pypsa-app-console` | Where the console keeps its SQLite file |
| `CONSOLE_HOST` | `127.0.0.1` | Host the receiver/console binds to |
| `CONSOLE_PORT` | `4318` | Port the receiver/console binds to |
| `CONSOLE_BEHIND_PROXY` | `false` | Required `true` for a non-loopback host |

### API routes

All routes sit under the console's own base URL:

- `POST /v1/traces` - the OTLP/HTTP trace export endpoint apps send spans to.
- `GET /healthz` - liveness.
- `GET /api/sessions` - the span-derived session list, one row per session record (`?source=`,
  `?outcome=`, `?stage=`, `?signal=`, `?batch=` filters).
- `POST /api/sessions` - create a session in the app.
- `GET /api/sessions/{session_id}` - one session's detail: its row, record, label and whether it is
  in this week's review queue.
- `GET /api/sessions/{session_id}/conversation` - the conversation rebuilt from its spans.
- `GET /api/sessions/{session_id}/toolsets` - each model call's tool-definitions hash and whether it changed.
- `GET /api/tool-definitions/{digest}` - the tool definitions stored under one hash.
- `GET /api/graph/definitions` - the stored context graph versions, the most recently seen first;
  `GET /api/graph/definitions/{hash}` - one version's nodes and edges. The console fetches a
  definition from the app when a span shows a hash it does not hold, which needs an admin app user.
- `GET /api/sessions/{session_id}/walk` - its walk through the context graph, read from its spans:
  the branches, the steps with their facts and edges, and at level `content` what each step was
  handed and gave back. A session without spans answers `missing: "no_spans"`.
- `GET /api/sessions/{session_id}/artifacts` - its artifacts.
- `GET /api/sessions/{session_id}/runs` - its runs.
- `POST /api/sessions/{session_id}/compose` - post a user message.
- `POST /api/sessions/{session_id}/sim-reply` - let the sim draft and post the next user line.
- `GET /api/sessions/{session_id}/turns/{message_id}/spans` - a turn's span tree.
- `GET /api/sessions/{session_id}/turns/{message_id}/prompt` - a turn's `PromptDocument`.
- `GET /api/sessions/{session_id}/live` - an SSE stream of a session's spans as they arrive.
- `GET /api/spans/{span_id}` - one span's detail.
- `GET /api/prompt-diff?a=&b=` - the diff between two `<session_id>/<message_id>` refs' prompts.
- `GET /api/review` - this week's review queue, drawn on first read.
- `PUT /api/sessions/{session_id}/label` - label a session; `GET /api/failure-modes` - the failure modes labels used so far.
- `GET /api/sessions/{session_id}/persona-draft` - a persona YAML draft from the session, to seed an eval case.
- `GET /api/projects`, `GET /api/models`, `GET /api/personas` - the app's projects and models, and the packaged personas.
- `GET /api/schedules`, `POST /api/schedules`, `PUT /api/schedules/{schedule_id}`, `DELETE /api/schedules/{schedule_id}`, `POST /api/schedules/{schedule_id}/run` - schedules.
- `GET /api/batches`, `GET /api/batches/{batch}/branches`, `GET /api/batches/{batch}/digest`
  (markdown), `POST /api/batches/{batch}/cancel` - batches.
- `GET /api/settings`, `PUT /api/settings` - the console's settings, with the last finished A/A batch's split.
- `GET /api/settings/connections` - the read-only connections card: app URL, version and admin rights, the telemetry level per source, which keys are set and the untrusted senders this week.
- `POST /api/feedback` - user reports (public); `GET /api/inbox` (filters `kind`, `service_name`, `trusted`, `status`; optional `limit`, `offset`), `PUT /api/inbox/{feedback_id}/triage`, `GET|PATCH|DELETE /api/inbox/{feedback_id}`, `GET /api/inbox/{feedback_id}/images/{index}` - the inbox.

### Evals

The packaged persona pool is listed by `GET /api/personas`: `kind`, `key`, `topic`, `country` and whether a late stage is scripted.

#### Personas

One YAML file per kind under `console/evals/personas/`, read in kind order:

| Kind | Who | Setup | Turn cap |
|---|---|---|---|
| `concept` | wants an energy-system idea explained | a fresh project | 6 |
| `app` | a new user asking how the app works | a fresh project | 6 |
| `network` | brought a PyPSA network (`network:`, a path under the app repo), wants it read | the file uploaded before the first turn | 10 |
| `study` | wants a study built and run (the original interview candidates) | a fresh project | `CONSOLE_MAX_TURNS` |

Every persona has a `situation`, an `opener`, `hidden_details` it reveals only when asked and
a `goal` the sim and the fidelity judge work from; `must_not` lists tools the assistant should not call, as
`tool:<name>[:<args substring>]` entries the metrics check (`tool:study_scope` flags a
concept chat that moved into the study); any other entry is read by nothing. `max_turns`
sets the cap. A study persona keeps its `topic`, `country` and optional `followup`; the others
need a `slug`. The sim's instructions come from
one template per kind (`console/evals/sim.py`); every kind ends its interview with the single
word DONE, a study also says CONFIRMED to the plan.

A persona also carries `tier: regression | capability` (default `capability`; promoting a case
is a one-line edit) and an `expect` block of outcomes read back through the app's API after the
interview: `stage` (`scoping`, `bundle`, `run`, `results`), `report`, `charts`, `max_charts`,
`bundle_verdict`, `run_submitted` and `hidden_asked`, plus the `must_not` rules above. A case
passes when every expectation holds; an expectation a batch's `until bundle` makes unreachable is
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

#### Batches

A batch is started by a schedule (its cron time) or by run-now on the Schedules page. Starting
one writes a `batches` row that freezes the request (tier, personas, trials, until, reuse), so
editing the schedule later does not change a queued batch; deleting it fails the batch
(`schedule deleted`) before it starts. The console then runs the worker for
that row, `python -m console.evals.worker <batch>`, an internal subprocess with no flags of its
own. The worker draws the persona variants with the batch id as seed, runs the interviews (four
chat workers, one study worker), records each outcome and exits `1` when a regression-tier trial
failed, `0` otherwise, `2` on a config error. Reuse skips a trial recorded under the same key
(persona, pins, trial index) within `CONSOLE_REUSE_WINDOW_DAYS` (7), unless it was `infra`; the
interview is recorded as reused.

### Store

The console keeps everything in one SQLite file, `spans.sqlite` under `CONSOLE_DATA_DIR`: spans,
schedules, settings, batches, trials, outcomes, branch trees and feedback. Numbered migrations
create the schema (`console/store/migrations.py`); the console opens a file at the current
version and migrates an older numbered one forward. A file that holds tables but no
`schema_migrations` table was made by an earlier console version: the console refuses it and
exits 2, naming the file. Point `CONSOLE_DATA_DIR` at an empty directory instead; nothing is
imported from the old file. The console and the batch worker are two processes on the one file,
coordinated through WAL and a busy timeout.

There are no evidence files. A batch's request is frozen on its `batches` row when it is
enqueued, each interview's full `Outcome` is one `outcomes` row (keyed by batch and interview
name), and the batch digest (`GET /api/batches/{batch}/digest`) is computed from those rows.

`<name>` is `<batch>-<persona name>`: `<kind>-<key>` for a chat kind,
`<key>-<country, lowercase>` for a study - the same name the interview's session and its
`eval-<name>` project are created under, so the app's project list reads as the batch index.

### Outcome fields

One `console.evals.outcome.Outcome` per interview, stored as one `outcomes` row:

| Field | Meaning |
|---|---|
| `name`, `batch`, `kind`, `key`, `topic`, `country` | Identity - `key` is the persona's slug (a study's topic when it has none) |
| `assistant_models` | The session's resolved model per node (`node_models`), e.g. `{"chat": "model-id"}`; results show and group by the sorted `node=model` label |
| `session_id`, `project_id`, `report_ids` | The session and project this interview ran in, and the reports its messages linked |
| `status` | See "Status vocabulary" below |
| `error` | The exception repr when `status` is `infra`, else `null` |
| `turns_used` | User turns sent (a resume's own reply is not a turn) |
| `bundle_produced` | Study: whether the study ever dispatched a run, by `submit_bundle` or by `run_config` on the change path |
| `runs` | Study: one `RunRecord` per oracle run: id, terminal run status, parsed verdict, wall time |
| `charts` | `chart` and `chart-ref` parts produced over the interview |
| `checks` | Study: one `StudySnapshot` (stage, bundle review findings, `dry_run_ok`, `review_current`; or `null`) per stage - `scoping`, `pre-bundle`, `post-oracle` |
| `closure` | Study: the late-stage persona drawn: `satisfied`, `explore`, `rerun-replace`, `rerun-compare`, `scripted`; `satisfied` for every other kind |
| `post_result_turns` | Study: user turns sent after a pass verdict's results were presented |
| `wall_seconds` | Wall-clock time for the whole interview |
| `tokens`, `sim_tokens` | Consultant and sim token totals |
| `metrics` | `Metrics`: turns to DONE, whether the cap was hit, tool calls by name and by agent, tool errors, errored turns, charts, chart lines in the Project report, `must_not` tool-rule hits, reply length, tokens - everything countable without a model |

### Summary fields

One `console.evals.outcome.Summary` per batch, computed from the batch's `outcomes` rows:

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
| `complete` | The interview reached its terminal sentinel: the sim said DONE (a study: after results were presented, or at `until bundle` once a bundle was submitted) |
| `stalled` | Study: the oracle attempt cap was exceeded, or a post-oracle gate never resolved |
| `budget` | The consultant+sim token cap (`CONSOLE_TOKEN_CAP`) was exceeded |
| `max-turns` | The kind's turn cap (`CONSOLE_MAX_TURNS` for a study) was reached with no terminal sentinel seen |
| `infra` | An unexpected error - a turn errored twice, a timeout, an upload that failed, or any other exception; see `error` |

### Porting notes

Ported from zygon's `evals/interviews/run.py` (the loop, closure assignment, outcome
shape) and `user_sim.py` (persona template, closure blocks). What changed:

- **The oracle is the runs pipeline**, not a shelled `bin/harness oracle` subprocess - the
  settle event that resumes the chat after a `submit_bundle` or `run_config` dispatch carries the `run-ref`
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
  the app's `event`-role message text is matched against `Study verdict: <verdict>`
  directly, since the driver never shells the oracle itself.

Not ported at all: `backends.py` CLI transports, `SESSION ABANDONED` (no consultant
sentinel exists to abandon), cost caps and the `OraclePane` TTY (nothing here shells a
metered subprocess), and `user_data` candidates (no chat-file hand-off exists).

## Frontend

A Vite + React + TypeScript console, in `frontend/`, that builds to `console/static/` and is
served by `python -m console` (the app's static mount picks it up once `index.html` exists there).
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

Run `python -m console` pointed at the built `console/static/` to see the console at
its own root.

### Console walkthrough

- **Overview** (`/`) - the home page: a tile per tier, the running batch, reviews, reports and
  receiver health.
- **Graph** (`/graph`) - a stored definition of the app's context graph, drawn as a map:
  interactive nodes in a row, autonomous and job nodes below, `next` solid, `spawn` dashed,
  conditions as edge labels. Selecting a node shows what it declares (tier and model, accepted and
  report fields, facts, writes, tool families, edges) and its prose. A picker reaches older
  versions, and `?version=` and `?node=` make a view linkable.
- **Sessions** (`/sessions`) - the session list (`GET /api/sessions`), with source, outcome, stage,
  signal and batch filters and a "Start session" dialog. The dialog picks a project and model, then an opener: type text
  directly, or pick a packaged persona whose `opener` line seeds the conversation.
- **Session** (`/sessions/{id}`) - the header (live chip, model, batch), the turn timeline down
  the left rail, a tab strip and the record panel on the right. The tabs: **Conversation** (the
  conversation rebuilt from spans: text, tool calls with nested subagents, ask, chart, report and
  run cards), **Trace** (the turn's span tree and one span's full detail - system instructions,
  tool definitions, messages), **Graph** (the session's walk through the context graph as one lane
  per branch, the selected step's detail beside a small map of the graph version the session ran
  on; "Open in Trace" jumps to the step's turn and span), **Prompt** (the reconstructed first model
  request, diffable against another turn's, and the tool set each model call saw), **Artifacts**
  (the bundle YAML from the session's latest `write_bundle` call), and **Runs** (anything a turn
  kicked off). The record panel shows the session record and signals, an
  eval trial's verdict, and the label form when the session is in this week's review queue. The live chip
  goes green once the session's SSE span stream (`GET /api/sessions/{id}/live`) is open, and the
  timeline/trace tab re-fetch without a refresh as spans arrive.
- **Composer** - pinned under the tab strip: a textarea plus "Send as user" posts free text to
  `POST /api/sessions/{id}/compose`; "Let the sim answer" (beside a persona picker) posts to
  `POST /api/sessions/{id}/sim-reply`, which drafts the next user line from the conversation so
  far and sends it the same way. Both are SSE responses the composer reads by hand (`readSse` in
  `lib/sse.ts` - `EventSource` can't POST): the composer disables for the stream's duration, a
  sim reply's drafted text appears in the (disabled) textarea while its turn streams, and the
  session's queries are invalidated once the stream ends.

**The opener flow**: "Start session" never sends the opener to `POST /api/sessions` - it rides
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
Regenerate it after any route or schema change in `console/app.py`, `console/api/` or `console/ingest/`:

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
