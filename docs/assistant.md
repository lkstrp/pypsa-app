# The assistant

A per-project chat that reads the project's networks, runs analyses as code in the sandbox,
starts and watches runs, and writes reports, charts and tables.

## What it can do

The assistant works through tools, grouped in families. A family shows up only while its
condition holds, so the list a session sees depends on the mode and the project.

| Family | Tools | Available when |
| --- | --- | --- |
| `exec` | run Python and shell, read, write and edit files, copy a knowledge card's analysis code into the project, fetch cluster files, dry-run a workflow | execution is active |
| `runs` | start a run from a config, cancel a run, read a run's status, monitor a run | always |
| `documents` | list and read the project's reports, maps, charts and tables, save a document, create and edit a report | always |
| `charts` | create and adjust a chart, create a table, read what a chart kind accepts, place figures on a board, read a chart back | always |
| `networks` | list the project's networks | always |
| `knowledge` | list topics, read a topic card or how the model answers it, read a quantity, data quality, a method or a carrier, list carriers, list the registry's models | the knowledge base is present |
| `katalog` | list the Katalog's solved runs of the project's model, attach a run's files to the project | the project is bound to a model |
| `policy` | policy coverage and policy queries | the knowledge base is present |
| `backends` | register a cluster from an ssh alias | local mode |
| `study_specs` | settle or drop a spec, check the study | the node is `study_scope`, `study_change`, `study_bundle` or `study_results` |
| `study_change` | revert workflow edits left in the checkout from before the study | the node is `study_change` |
| `study_bundle` | write and submit a bundle | the node is `study_bundle` |
| `study_close` | close the study | the node is `study_results` |
| `diagnosis` | `diagnosis` | execution is active |
| `bundle_review` | `bundle_review` | execution is active |

`diagnosis` hands a failed run to a specialist, which diagnoses it and applies a config fix
checked by a dry run; it is available while execution is active.

### Studies

A study scopes your case into settled specs, makes the changes, runs them, reads the result
and is closed. Where code execution is available, scoping hands over to the change stage,
`study_change`. This is the default. The stage's text is `graph/study_change.md`.

- Leftover edits. When the study first reaches the stage, workflow files that already differ
  from the project's original version are listed, and the assistant asks whether to keep
  them (default) or revert them. Reverting restores file contents, which removes files that
  are new, and never moves the branches, `HEAD` or index of a registered checkout.
- Changes. The assistant attaches the reference run (which also places its config at
  `katalog/<run>/config.yaml`), writes the study's config as one file under
  `config/study/`, makes any edit in the checkout, dry-runs the workflow, presents each
  change and asks once, Go or Not yet.
- Key check. On Go it starts the run with `run_config`. First, code compares the study's
  config with the reference run's (the project's own without one), and each changed key has
  to exist, have the right type and be read by something. It reads the edited checkout, so a
  key that a workflow edit introduces counts. A failure refuses the run and names the key.
- Verdict and results. The run belongs to the study. Its verdict passes when it finished and
  its solved network exists. Whether the result is plausible is not part of the verdict: the
  assistant compares it with the reference run. On a pass the study moves to the results
  stage, where it is reported and, once you are done, closed. A refinement goes back to the
  change stage.

The setting `agent.study_controls`, off by default, keeps the bundle, its gate and the
reviewer instead: scoping then hands over to `study_bundle`, as it also does without code
execution. Workflow files cannot be edited on that path. Before submitting, the assistant
checks the bundle, then the reviewer reads the workflow checkout, dry-runs the config and
checks the cited cards. Each finding is blocking or advisory. The assistant either fixes a
blocking finding or argues it to you with the evidence; both end in another review, and a
blocking finding blocks submission until a review clears it. It shows you the bundle with
the review's summary, and submits only on your yes. A bundle changed after its review needs
a new one. A deployment without execution has no reviewer, so its bundles are submitted
unreviewed.

### Asking, figures and documents

The assistant asks its questions as cards, in any project chat: one batch of up to five,
each a choice, a number or free text, with a default where the card or the profile gives
one. While scoping a study, a card for a required study setting shows its place among them.
You answer every question on its card, and every choice has a free row for your own answer.
Leave a question empty if you cannot answer it; the assistant sees it as unanswered. Send the
cards and your answers reach the assistant as text on the next turn; anything the cards do not
cover you can type in your own words. Before it submits a bundle, it asks for your
confirmation the same way.

Beside a reply, the assistant may point at one figure that carries the reply's point, and never
twice at the same one in a session. Say "no charts" and it stops for the rest of the session.

Reports, maps, charts and tables are documents: a save adds a version, and the assistant's saves are
marked "with the assistant" and carry the chat they came from. While one person types in a report
or edits a map, the autosaves keep about one version per ten minutes, plus the last. A save made
from an older version than the current one is refused with the current document, and the assistant
reads it again before retrying. A chart on a board must keep fitting it: a save the board would not
place is refused. A turn that changed tracked files ends in a commit, and Undo on its card adds a
commit that reverts it (see [History](workdirs.md#history)). Undo also takes back what that turn
wrote to documents: a document the turn created is deleted, and one it edited gets a new version
holding the text from before the turn, written by the user who undid it. A chart the turn created
stays while a board or a report uses it or when someone kept it, and stays unlisted when the reply
shows it. An earlier chat chart the turn put on a board or in a report leaves the project's lists
again under the same conditions. A document someone changed after the turn is left as it is, and the
card says so. Other people's versions are never removed, so Restore in the document's history brings
any of them back.

History is a section of the inspector on a report or map tab. It names the author, "with the
assistant" where it applies, and "from a chat by <name>", then lists the versions newest first,
each older one with the chat it came from.
The origin is a button for the person who owns that chat: it shows the chat on that session and
scrolls to the message. For everyone else it is plain text. In a forked project the versions from
messages the fork copied link to the fork's own chat, and only those from messages it did not copy
are plain text. Viewers see the list without Restore.
On a board, a figure with a document has "About this figure" in its toolbar, which opens the same
list in a dialog.

A report can carry a figure the typed charts cannot draw. Ask the assistant for one and it
writes the image into the project with Python, under `figures/`, and embeds it as
`![caption](figures/plot.png)`; you can write the same line for any image in the project. A
relative path resolves against the report's project directory, and the image displays inline
under the project's access rules. PNG, JPEG, GIF and WebP display; an SVG still downloads,
and an absolute `https://` image renders as before. A missing file shows as a broken image
with its caption. The same line in a chat reply displays the image the same way.

Files that live only on a compute cluster are visible to the assistant. It reads one
without asking, fetching it to the hub on the way. Whole directories it fetches on purpose
with `fetch_files`. Both need a bucket: in local mode retrieved inputs stay on the cluster (see
[backends.md](backends.md#without-a-bucket-the-project-folder)).

### Tables and item tabs

A table draws a statistic, or the rows of a CSV or NetCDF file, for exact values. It shows in
the chat at the version the turn made, with up to 1,000 rows and a footer with the full count.
Its card can open it as a tab, adjust it, download the CSV, add it to a report and keep it. A
report cites it as a `::table` line, so the report holds no copy of the data.

"Open as tab" on a chart or table card, a changed chart or table on the turn card, the
assistant showing one and a tab link all open the item as a tab of its own, which always draws
the current version. A tab that is already open is focused. A tab link opens the new tab in the
focused group. The others open it beside that group: with two or more groups it goes into the
group to the right of the focused one, else the one to its left. With one group it gets a new
group on the right if the window has room for it beside the chat, else it joins that group.

### Showing a section or a figure

The assistant can open a tab on a section, or on a figure inside it, and it rings the figure
once it is on screen. A network has the sections Map, Results and the like; a figure belongs to
the boards (Results, Inputs, Compare and a project file's Figure). A project file opens as its
own tab, `file:<path>`. Undo turn returns the tab to the section it was on.
Pointing at a figure that is already shown leaves no undo step.

With every message, the assistant is told which section each shown tab has open and which
figure is focused, for example `open at #results/energy-flows`. It sees what you are looking at
without asking. A compare tab reports neither, and a figure focused before a reload is
remembered but is not rung again.

## Choosing the model

Each node of the assistant's graph names a model tier: `fast`, `standard` or `frontier`. The chat
node asks for `standard`. An admin, or the single user of a local install, maps each tier to a
model from the instance's curated catalogue in the settings page, which also lists the catalogue
and tests the connection. The mapping is the live setting `PYPSA_APP_AGENT_MODEL_TIERS`, a JSON
object such as `{"standard": "provider/model"}`. A tier without a mapping runs on the first model
in the catalogue, sorted by id, so a fresh install with one model needs no mapping. Boot warns about a
mapping to a model outside the catalogue, whose turns are refused until an admin enables the model or
remaps the tier. The settings page refuses to disable a model a tier maps to until the tier is
remapped. A turn's titles and compaction use the model of its step.

An instance configured through the environment syncs the catalogue once at boot while it is
empty, so it is ready without an admin opening the settings page.

## The knowledge base

The knowledge base holds topic cards, carriers, methods, per-country data quality and the
policy registry. The cards form a registry: model-free general cards plus one directory per model
with its manifest and model cards. It ships inside the wheel and the image. The api reads the
manifests (model listing, project creation, settings validation) and the worker reads the cards.

A question about the user's own case is answered from the model's registered solved runs where
they can answer it, and as a slow exchange: the assistant first agrees with the user on what is
sought, then takes one step per reply (which runs, the inputs only the user knows, the
computation with the cards' own code, the verdict and its figures, what the numbers do not show).
A user who asks for everything at once, with typical values, gets it in one reply. A new model
run through a study is offered only when the solved runs cannot answer the question.

Each project is bound to the instance's `PYPSA_APP_APP_DEFAULT_MODEL` at creation. The Projects page has no model select. The knowledge tools are offered whenever the base is present. In a project bound to a model, the card index lists every
general card and marks the ones the model has no section for (`[no <model> section]`), and
reading such a card returns the general concept with a one-line note. A project bound to no model, or a
chat outside any project, takes the general-only path: the index and `list_topics` read the general
tree, `get_data_quality` and `get_input_figures` say no model is bound, and the study gate stays
closed. `list_models` returns the registry with each model's card metadata, pinned ref, card
counts and which one is the default, so the assistant can say which models exist and which fits.

### How a project's model is chosen

A project's model is set at creation and does not change. In server mode a new project whose
model has a published template is bound to it, and its directory stays empty until something needs
the source: a read or change of a workflow file, a dry run, a study check or a run. The template
then fills it (see [workdirs](workdirs.md#unfilled-and-filled-projects)). A project whose model has
no template has no source and no way to get one.

In local mode a provisioned project has no source. Register a checkout of the workflow as a
project to edit or run it.

## Configuration

The model connection and agent limits below apply in both modes, described in
[configuration.md](configuration.md). The model connection is a stored setting, written from the admin page's Models tab (server mode), the settings page (local mode) or `pypsa-app manage settings set`. A variable set in the environment pins its field, and the write is refused.

The key is used only for the base URL it was saved for:

- Changing the base URL clears the stored key, so enter the key for the new one with it.
- A base URL changed in the environment leaves the stored key unused until you enter it again.
- A key set in the environment locks the base URL, and a stored one is ignored. Set both there: with
  `PYPSA_APP_AGENT_LLM_API_KEY` alone, the key goes to the default provider.
- When the environment moves the base URL away from a stored one, the next start removes the stored
  URL, the enabled models and the stored tier map, then enables the first model of the new endpoint.
- A key needs an `https://` base URL, or `http://` on a loopback host. Without a key any URL works.

In server mode the catalogue is synced at boot, and the Models tab lists it and tests the connection. Local defaults for the limits are looser: 60 tool
calls (`PYPSA_APP_AGENT_TOOL_CALL_BUDGET`), 600 s per exec call, 1800 s per turn and 256 KiB of output.

A secret is not taken as an argument. Pipe it, or leave the value out on a terminal to be prompted:

```bash
printf %s "$KEY" | pypsa-app manage settings set agent.llm_api_key
```

- `PYPSA_APP_AGENT_LLM_API_KEY` and `PYPSA_APP_AGENT_LLM_BASE_URL` for the model provider.
- `PYPSA_APP_AGENT_TURN_TIMEOUT` for the limit on one turn, and `PYPSA_APP_AGENT_TOOL_CALL_BUDGET` for its tool calls.
- `PYPSA_APP_AGENT_EXEC_TIMEOUT`, `PYPSA_APP_AGENT_EXEC_OUTPUT_CAP`, `PYPSA_APP_AGENT_EXEC_PYTHON` and `PYPSA_APP_AGENT_DRYRUN_TIMEOUT` for execution calls.
- `PYPSA_APP_APP_KNOWLEDGE_DIR` points the assistant at a registry root, from a checkout of the knowledge base, instead of the bundled one; in server mode the path must be visible in both the `api` and `worker` containers.

### Tracing

The assistant can export OpenTelemetry traces: one `turn` span per assistant reply, tagged with the
session and message id, with pydantic-ai's model request and tool spans beneath it, over OTLP/HTTP.
Export needs both a `PYPSA_APP_INFRA_TELEMETRY_LEVEL` other than `off` and an OTLP endpoint
(`OTEL_EXPORTER_OTLP_ENDPOINT`). The endpoint alone sends nothing, and `off` (the default) exports
nothing whatever the endpoint says.

| Level | Sends |
| --- | --- |
| `off` | Nothing. |
| `metadata` | Span names, timings, token counts, tool names, the keyed user and project hashes (`pypsa_app.user_hash`, `pypsa_app.project_hash`), exception types, a budget stop's status message (`UsageLimitExceeded: <budget>`, the assistant's own text, which names no balance when the credit ran out) and the walk's skeleton only. The skeleton is, on each `turn` span and each `node:<id>` span of a called node, the node, step and branch id (`pypsa_app.node_id`, `pypsa_app.step_id`, `pypsa_app.branch_id`), how and from which step it was entered (`pypsa_app.step_via`, `pypsa_app.step_from`), the step's status when the span ends (`pypsa_app.step_status`), the graph definition's hash (`pypsa_app.graph_hash`) and, on a `turn` span, the gating facts the node declares (`pypsa_app.fact.*`). A `node:<id>` span also carries the session id, whether the call blocks (`pypsa_app.blocking`) and, once the branch has reported, its outcome (`pypsa_app.outcome`). A watch exports two short `node:watch` spans under one step id, one on arming (status `waiting`, no outcome) and one on ending (status `closed`, with the outcome). No prompts, tool arguments, tool results, message content or exception messages. |
| `content` | Everything in `metadata`, plus prompts, tool arguments and results, message content and full exception text. The `turn` span also carries how the turn was prompted (`pypsa_app.prompt_kind`: `user`, `answers` or `event`), the answers JSON of an answers turn (`pypsa_app.answers`) and the user's own words typed beside the answers (`pypsa_app.own_words`). The walk adds its payload: the received fields and note (`pypsa_app.received`, `pypsa_app.received_note`), the report's fields and note (`pypsa_app.report`, `pypsa_app.report_note`) and the values the step's tools wrote (`pypsa_app.values`). |

The user and project hashes are keyed with `PYPSA_APP_INFRA_TELEMETRY_SALT`, which is required for `metadata` and
`content`; use a distinct secret value per instance. The raw ids are never exported.

`content` suits only an instance whose users know their conversations are exported.

To send traces to a receiver that requires a bearer token (the console's
`CONSOLE_RECEIVER_TOKEN`), set the standard
`OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20<token>`.

#### Feedback

**Send feedback** in the account menu relays a report (kind, comment, optional contact, up to three
screenshots) through the app to the console route named by `PYPSA_APP_INFRA_FEEDBACK_SINK`. Nothing leaves the
machine until the user presses Send. Local mode defaults `PYPSA_APP_INFRA_FEEDBACK_SINK` to the public feedback
endpoint at `https://feedback.pypsa.org/api/feedback`. Server mode has no default and sends nothing until an
operator sets it. An empty value turns feedback off in either mode and hides the menu item.

The assistant can also draft a report as a card in the thread, and the report goes out only when the user clicks Send.

The relay sends `PYPSA_APP_INFRA_FEEDBACK_SINK_TOKEN` as the bearer token when it is set, and no bearer otherwise.
It never reuses the `Authorization` entry of `OTEL_EXPORTER_OTLP_HEADERS`, so a console that takes both traces and
feedback needs its `CONSOLE_RECEIVER_TOKEN` in both places. Every report carries the service name, mode and
app version. The dialog's **Include diagnostics** switch gates the rest. The **What's sent** view
shows the report before it leaves; the staff `reporter` below is added by the server and does not
appear there.

A report always contains:

- the kind, comment and optional contact
- up to three screenshots
- the service name, mode and app version
- its origin: the dialog, or a card the assistant drafted
- the sender's email as `reporter`, when it is listed in `PYPSA_APP_INFRA_FEEDBACK_STAFF`

With **Include diagnostics** on, it also contains:

- the route and the user agent
- the open chat's id
- the last client errors and warnings, and failed API calls
- the environment: window size and pixel ratio, WebGL support and renderer, theme, the active
  project and network ids, the open map's camera and its layers (id, type and visibility), and the
  last visited routes
- in local mode only, a snapshot of the open chat's transcript
- for a report the assistant drafted, the drafting turn's id and the tool calls it names: each
  call's name, arguments and error, in either mode

Project, map and layer names are never sent; the network id is its project path, which usually
carries its file name. The renderer string is sent on purpose: the
user agent is already sent, the report is pseudonymous apart from staff reports, and **What's sent** shows it so the user can
switch diagnostics off.

With the switch off, the report holds only the always-sent items; the diagnostics fields are empty.

Server mode never sends a transcript, only a drafted report's tool calls, and it sends the user id
hashed with `PYPSA_APP_INFRA_TELEMETRY_SALT`, or no user id when no salt is set. A user whose email
is in `PYPSA_APP_INFRA_FEEDBACK_STAFF` is also named by that email. It strips nothing else.
