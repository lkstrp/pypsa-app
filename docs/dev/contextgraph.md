# Context graph

The language for what context a piece of work gets and how work is handed on, and the
`contextgraph` package that holds it. The package is standalone: it imports nothing from
the app and nothing from pydantic-ai, makes no model calls, and nothing in the assistant
uses it yet.

## Terms

- **Graph**: one for the whole app, holding every node and edge. It lives in code, one
  Python file per node, collected from a folder.
- **Node**: a base context: who does the work, with which instructions and tools. Its kind is
  one of three:
  - **interactive**: a model together with the user;
  - **autonomous**: a model alone;
  - **job**: code or compute, no model. It may carry `run`, an opaque reference to its
    code that the engine stores and never calls.

  A node declares the fields it **accepts**, the scope keys it **reads** and **writes**, the
  project **facts** its conditions may read, its
  **tools** (opaque to the package), its edges, and whether it may **report** and with which
  fields. A model node (interactive or autonomous) has its prose in a markdown file beside
  it.
- **Entry**: a mark on a node. A session starts at an entry node named by the caller.
- **Edge**: declared on the source node with the target's id, because the graph has cycles.
  - **`next`** hands the work over to the target.
  - **`spawn`** starts a side branch at the target. A spawn edge is **blocking** or not, and
    may map report fields **into** scope keys of the spawning branch.
  - Any edge can carry a **condition**: a Python function `(scope, facts) -> bool` over the
    branch scope and the node's declared facts, referenced directly. The edge is available only
    while it holds.
- **Step**: a node plus the session context passed to it, with its own thread and a status of
  active, waiting or closed. The same node can get several steps in one session.
- **Branch**: a chain of steps joined by `next`. The main branch never ends and only visits
  interactive nodes. A side branch is started by a spawn edge and ends with exactly one
  report.
- **Scope**: each branch has a keyed scope that only its own steps write. The session scope is
  the main branch's scope. Project facts are not scope: the engine
  reads a declared fact fresh from a caller-supplied provider on every condition check and
  stores none.
- **Handover**: what crosses a `next` edge.
- **Brief**: what crosses a `spawn` edge.
- **Report**: what a side branch returns, with an outcome of done, failed or cancelled.

Handover, brief and report carry declared fields plus an optional free note.

## Rules

- Only handover, brief and report cross between steps. A thread never crosses. A side branch
  sees only its brief, not its parent's scope.
- A node can have several `next` edges, and exactly one is taken when the step closes. At
  interactive and autonomous nodes the model picks among the available edges and code can
  refuse. At job nodes code picks from the outcome.
- The available graph of a session is the set of edges whose condition holds. Nothing about
  cuts is stored.
- Forwards only: a closed step is never reopened. Returning to a node is a new step with a new
  handover.
- A step closes by taking `next`, or, where its node may report and it is on a side branch, by
  reporting. A step on the main branch can only close by `next`.
- Taking a spawn edge leaves the spawning step open. While a blocking side branch is open, the
  spawning step cannot take `next`.
- A blocking side branch reports to the step that spawned it. A non-blocking one reports to
  the current step of the parent branch. If a side branch dies, the engine writes a failed
  report for it.
- Side branches can spawn side branches, with no depth limit.
- The spawning step and the user can cancel a side branch. It closes forwards with a cancelled
  report.
- One step holds the conversation at a time. A main step waiting on a blocking side branch
  still holds it and can chat. An interactive node on a side branch takes it until that branch
  reports.
- A step may wait for the user, an outside event or a side branch, for any length of time.
- A session has no finished state.

## Node files

A graph is a folder. Each `*.py` file directly in it whose stem does not start with `_`
defines exactly one module-level `node`. The loader imports each file by path and does not
recurse. A `_*.py` file (including `__init__.py`) is a helper, not a node, and needs no
markdown. Helpers import first, and while the node files import each is also importable by
its bare stem (`from _conditions import specs_settled`); the previous entry of that name is
restored afterwards, so two folders can each have a `_conditions.py`. A helper that fails to
import is a `node-file` violation named by its stem. A model node's prose is the markdown
file with the same stem as its node file; the id is free and need not match the stem.

```python
# plan.py, beside plan.md
from contextgraph import Fields, Interactive, Next, Spawn

from mygraph.conditions import plan_settled
from mygraph.tools import search_datasets


class Accepts(Fields):
    study_type: str


node = Interactive(
    id="plan",
    accepts=Accepts,
    reads=("study_type",),
    writes=("plan",),
    tools=(search_datasets,),
    next=(Next("run", when=plan_settled),),
    spawn=(Spawn("investigate_dataset", blocking=False),),
)
```

Every definition is a frozen, strict Pydantic model that forbids unknown fields. A misspelled
argument, a list where a tuple belongs, a `when` that is not callable, an `accepts` or
`report` that does not subclass `Fields`, a fact name that is not lowercase snake case or is
duplicated, a duplicate edge target within `next` or within
`spawn`, or a duplicate scope key fails when the file is imported. `Spawn` has no default for
`blocking`. `into` maps a report field to a scope key, and two fields mapped to one key fail.
A `report` of None means the node may not end a side branch.

## Boot checks

`load_graph(folder)` returns a `Graph` or raises one `GraphError` listing every violation,
one line each as `<node>: [<rule>] <detail>`. A node file that fails to import, defines no
`node` or defines something that is not a `Node` is a `node-file` violation, named by its file
stem. These stop the load before the checks run. The eight checks then all run together:

| # | `Rule` | The graph must hold |
|---|---|---|
| 1 | `unique-ids`, `edge-target` | Node ids are unique and every edge target exists. |
| 2 | `entry` | At least one node is an entry. Named `<graph>`. |
| 3 | `main-branch` | Every node reachable from an entry through `next` edges is interactive and has a `next` edge. |
| 4 | `reaches-report` | Every spawn target reaches, through `next` edges, itself included, a node that may report. |
| 5 | `blocking-spawn` | A spawn edge whose branch can reach an interactive node, through `next` or `spawn`, is blocking. |
| 6 | `scope-key` | Every scope key a node reads is written by some node. A key a spawn edge maps `into` counts as written. |
| 7 | `prose-file` | A model node has its markdown file, a job node has none, and every markdown file has a node file. |
| 8 | `report-mapping` | Every field a spawn edge maps `into` is a field of the report of some node that may report and is reachable from the spawn target through `next`, itself included. Named by the spawning node. |

Rule 3 guarantees a declared way out, not an available one. If every condition on a node's
`next` edges is false, the step stays where it is.

Two checks happen when an edge is taken, because what they check is produced at run time:
the edge's condition holds, and the handover or brief fits the fields the target accepts.

`Graph` answers `ids`, `entries`, `node(id)`, `kind(id)`, `next_edges(id)`, `spawn_edges(id)`
and `prose(id)`. An unknown id raises `KeyError`, not `GraphError`: boot errors and run-time
lookups stay distinct.

## Session engine

`Engine(graph, store, facts=None)` starts and reopens sessions. `facts` is a `FactProvider`,
`(session_id, name) -> JsonValue`, passed to every session it starts or opens. A condition
reads `facts[name]`: the provider is called on each access and the value is a deep copy. `start(entry, fields=None, note=None,
session_id=None)` opens a session at an entry node, with a fresh uuid unless an id is given.
`open(session_id)` returns a handle on a stored session, or raises `KeyError`. A handle is
a `Session`. Ids are strings: the main branch is `main`, other branches and steps are
numbered in the order they were made (`b1`, `b2` and `s1`, `s2`, and so on).

Every call on a `Session` applies one checked change and saves it, or raises `Refused`
carrying a `Refusal` and saves nothing.

| Call | Effect |
|---|---|
| `take_next(step, target, fields, note)` | Closes the step and opens one at `target` on the same branch, with the handover. |
| `spawn(step, target, fields, note)` | Starts a side branch at `target` with the brief. The step stays open. Returns the branch id. |
| `write(step, key, value)` | Writes a declared scope key on the step's own branch. |
| `unset(step, key)` | Removes a declared scope key from the step's own branch, under the rules of `write`. An absent key is no error. |
| `append(step, entry)` | Adds an entry to the step's thread. |
| `report(step, fields, note)` | Ends the step's side branch with a done report. Returns the step it landed on. |
| `cancel(branch, by=None)` | Ends a side branch and everything under it with cancelled reports. `by` is the step that asks, or None for the user. |
| `fail(branch, note)` | Ends a side branch with a failed report. This is the engine's write for a branch that died. |
| `wait(step, on)` | Parks an active step until the user, an event or a side branch. |
| `resume(step)` | Makes a waiting step active again. |
| `deliver(step, event)` | Adds an event to a step waiting on an event, and wakes it. Delivery is per step, not per wait: callers correlate an event with the wait it is meant to complete. |

`available(step)` gives the `next` and `spawn` targets whose condition holds and whether
the step may report. `step(id)`, `branch(id)`, `state` and `holder()` read.

### Refusals

| `Refusal` | Raised when |
|---|---|
| `not-entry` | `start` names a node that is unknown or not an entry. |
| `not-an-edge` | The target is not a `next` or `spawn` edge of the step's node. |
| `condition-false` | The edge's condition does not hold on the branch scope. |
| `fact-undeclared` | A condition, run by `available`, `next` or `spawn`, reads a fact its node did not declare. |
| `no-fact-provider` | A condition reads a declared fact and the engine has no provider. |
| `fields-mismatch` | Handover, brief, report or start fields do not fit the declared fields. |
| `step-closed` | The step is closed. |
| `step-waiting` | The step is waiting, or asked to wait while it already is. |
| `blocked-by-side-branch` | `next` or `report` while a blocking side branch of the step is open. |
| `scope-key-undeclared` | `write` of a key the node does not declare. |
| `main-cannot-report` | `report` from a step on the main branch. |
| `not-reportable` | `report` from a node without a `report`. |
| `not-spawner` | `cancel` by a step that did not spawn the branch. |
| `main-cannot-end` | `cancel` or `fail` of the main branch. |
| `branch-closed` | `cancel` or `fail` of a branch that has reported. |
| `nothing-to-wait-for` | `wait` on a branch with no open branch spawned by the step. |
| `not-waiting` | `resume` of a step that is not waiting. |
| `not-waiting-for-event` | `deliver` to a step that is not waiting for an event. |
| `non-finite` | A written, appended or delivered value, or checked fields, hold NaN or an infinity, which JSON cannot carry. |

A refusal is checked before anything changes, so a refused call leaves the stored state as
it was. An unknown step or branch id raises `KeyError`, not `Refused`.

### Routing and cancel

A report is stored on its branch and on the step it lands on. A blocking branch lands on the
step that spawned it. A non-blocking one lands on the current step of its parent branch, so
a later step gets it, not the one that spawned it. A step waiting on a branch wakes when any
report lands on it.

`cancel` closes forwards and depth first. It ends every open branch under the target, deepest
first, then the target, each with a cancelled report that lands as above. A branch that has
already reported is left alone, and so are branches elsewhere in the tree.

A `done` report copies the fields its spawn edge maps `into` the parent branch's scope, under
the mapped keys and bypassing `writes`, after the branch closes. It does so for a blocking and
a non-blocking branch alike, so it holds after the spawning step has moved on. Failed and
cancelled reports, including the cascade's, copy nothing. The engine reads the mapping from
the graph at report time and never stores it on the branch.

### Holder

`holder()` is derived from state and never stored. It starts at the main branch's current
step and follows the latest open blocking branch of each step down, latest by the
number in its branch id, so a store that reorders JSON keys does not change it. The deepest interactive
step on that chain holds the conversation. A main step that waits on a blocking branch
keeps it until an interactive node on that branch takes it, and gets it back when the branch
reports.

### Store

State is plain JSON-able data: `SessionState.model_dump_json()` and `model_validate_json`
round trip it unchanged. A `SessionStore` has `create(state)`, `load(session_id)` and
`save(state)`; `InMemoryStore` is the one in the package.
`create` raises `ValueError` for a duplicate id and `load` raises `KeyError` for an unknown
one. The engine loads before and saves after each call, so a session can be carried to a new
store and engine and continue from there. A move is stop, copy, resume: the source takes no
further writes once copied. The engine does not enforce this, as a store has no notion of
ownership.

The suite is `tests/contextgraph/`: one valid fixture folder and one broken folder per rule
under `tests/fixtures/contextgraph/`, each paired with its exact `(rule, node)` set, and a
test that every `broken-*` folder on disk is covered. The `session` fixture folder drives
the engine tests, which assert refusals by `Refusal`, with scenario tests for the example
session, a nested cancel and a mid-session round trip through JSON.

## Today's app as a graph

`tests/fixtures/contextgraph/today/` writes today's assistant as a graph, on paper: the
nodes carry placeholder prose, stub tools and stub job logic, and nothing in the assistant
calls them. `tests/contextgraph/test_today_graph.py` loads it and
`tests/contextgraph/test_today_scenarios.py` walks it through the session engine.

| From | Edge | To | Condition |
|---|---|---|---|
| `chat` | stay, `next` | `chat` | none |
| `chat` | study, blocking spawn | `scoping` | none; maps `verdict` and `run_id` into `study_verdict` and `study_run_id` |
| `chat` | ad hoc run, side branch | `adhoc_run` | none; maps `status` into `run_status` |
| `chat`, `scoping` | clone, side branch | `workflow_clone` | none; maps `path` into `checkout` |
| `chat`, `findings` | diagnose, blocking spawn | `diagnosis` | run status `failed`, or verdict `fail` |
| `scoping` | specs settled, `next` | `bundle` | every required spec is set |
| `bundle` | spec dropped, `next` | `scoping` | a required spec is missing |
| `bundle` | review, blocking spawn | `bundle_review` | the `bundle_hash` fact is set; maps the review into `review_hash`, `review_findings` |
| `bundle` | submit, blocking spawn | `study_run` | specs settled, review hash equals the fact, no blocking findings, answer Submit, fewer than 2 attempts; maps `run_id` and `verdict` |
| `bundle` | verdict, `next` | `findings` | a verdict is set |
| `findings` | resubmit, `next` | `bundle` | verdict `fail` and fewer than 2 attempts |
| `findings` | close study, `next` | `close` | verdict `pass` and the `verify_network_ready` fact is true |

`chat` is the only entry and the whole main branch. A study is a blocking side branch
that starts at `scoping` with the topic and ends when `close`, a job, reports `verdict`
and `run_id` back to `chat`. Its scope dies with it, so the next study starts empty.
`_conditions.py` holds the specs condition and the attempt cap that `scoping`, `bundle`
and `findings` share, and the runs and `close` carry `run=` stubs.

### Findings

Clean:

- Facts: submit compares the review hash with the `bundle_hash` fact, and close reads
  `verify_network_ready`, with no code copying them into scope.
- The per-study scope: a second study starts with no specs, verdict, review or attempts,
  so a capped or closed study cannot lock submit.
- Leaving and closing: `cancel` on the study branch returns to `chat` with no verdict,
  and `close` reports the result onto `chat`.
- Mappings: reports reach conditions by `into`, with no copying code.
- `unset`: a resubmit deletes the stale verdict and review keys.
- Helpers: the specs condition and the cap live once in `_conditions.py`.
- `run`: a job's code has its own slot, apart from `tools`.
- The stage gates, the blocking reviews and the job side branches stay conditions and
  typed reports, as before.

Awkward:

- `chat` needs `Next("chat")`, a self-edge that rule 3 requires, to keep the main branch alive.
- A report has no condition, so close is gated through a `close` job that `findings` reaches.
- `scoping` and `bundle` both write `specs`, since a spec is dropped from `bundle`.
- Starting at a topic takes two calls: spawn `scoping` with the topic, then write `specs`.
- `bundle` declares the mapped keys in `writes` only so that it can `unset` them.
- Submit is a spawn of `study_run`, not a `next`, and the verdict moves the step on.

Cannot:

- Tools that change within a step, such as ones that appear when a skill loads: `tools` is fixed per node.
- Per-tool blocking, such as a clone that blocks only the tools needing the checkout. The
  tool handles it, as `run_config` refuses until `checkout` is in scope.
- A gate on the user's Submit or Not yet answer, unless a tool writes it to scope
  (`submit_answer`).

### Known deviations

- `Node.tools` and `Job.run` accept arbitrary objects.
- The state models are frozen but hold mutable dicts that only the engine mutates.
- `Spawn.into` is a dict.

The team revisits all three when state gets tables.
