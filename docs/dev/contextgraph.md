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
  - **job**: code or compute, no model.

  A node declares the fields it **accepts**, the scope keys it **reads** and **writes**, its
  **tools** (opaque to the package), its edges, and whether it may **report** and with which
  fields. A model node (interactive or autonomous) has its prose in a markdown file beside
  it.
- **Entry**: a mark on a node. A session starts at an entry node named by the caller.
- **Edge**: declared on the source node with the target's id, because the graph has cycles.
  - **`next`** hands the work over to the target.
  - **`spawn`** starts a side branch at the target. A spawn edge is **blocking** or not.
  - Any edge can carry a **condition**: a Python function over the branch scope, referenced
    directly. The edge is available only while it holds.
- **Step**: a node plus the session context passed to it, with its own thread and a status of
  active, waiting or closed. The same node can get several steps in one session.
- **Branch**: a chain of steps joined by `next`. The main branch never ends and only visits
  interactive nodes. A side branch is started by a spawn edge and ends with exactly one
  report.
- **Scope**: each branch has a keyed scope that only its own steps write. The session scope is
  the main branch's scope. There is no project scope: project facts are looked up with tools.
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

A graph is a folder. Each `*.py` file directly in it, except `__init__.py`, defines exactly
one module-level `node`. The loader imports each file by path and does not recurse, so
shared conditions or field models live in an importable module, not in a helper file in the
folder. A model node's prose is the markdown file with the same stem as its node file;
the id is free and need not match the stem.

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
`report` that does not subclass `Fields`, a duplicate edge target within `next` or within
`spawn`, or a duplicate scope key fails when the file is imported. `Spawn` has no default for
`blocking`. A `report` of None means the node may not end a side branch.

## Boot checks

`load_graph(folder)` returns a `Graph` or raises one `GraphError` listing every violation,
one line each as `<node>: [<rule>] <detail>`. A node file that fails to import, defines no
`node` or defines something that is not a `Node` is a `node-file` violation, named by its file
stem, as is a markdown file that is not readable UTF-8. These stop the load before the checks
run. Node files are imported, so their code runs before any check: load only folders trusted
as application code. The seven checks then all run together:

| # | `Rule` | The graph must hold |
|---|---|---|
| 1 | `unique-ids`, `edge-target` | Node ids are unique and every edge target exists. |
| 2 | `entry` | At least one node is an entry. Named `<graph>`. |
| 3 | `main-branch` | Every node reachable from an entry through `next` edges is interactive and has a `next` edge. |
| 4 | `reaches-report` | Every spawn target reaches, through `next` edges, itself included, a node that may report. |
| 5 | `blocking-spawn` | A spawn edge whose branch can reach an interactive node, through `next` or `spawn`, is blocking. |
| 6 | `scope-key` | Every scope key a node reads is written by some node. |
| 7 | `prose-file` | A model node has its markdown file, a job node has none, and every markdown file has a node file. |

Rule 3 guarantees a declared way out, not an available one. If every condition on a node's
`next` edges is false, the step stays where it is.

Two checks happen when an edge is taken, because what they check is produced at run time:
the edge's condition holds, and the handover or brief fits the fields the target accepts.

`Graph` answers `ids`, `entries`, `node(id)`, `kind(id)`, `next_edges(id)`, `spawn_edges(id)`
and `prose(id)`. An unknown id raises `KeyError`, not `GraphError`: boot errors and run-time
lookups stay distinct.

## What is enforced today

The package enforces the definitions and the boot checks. Sessions, steps, branches, scopes,
the edge-time checks, reports and the conversation holder belong to the session engine,
which is not built yet. The rules above describe that engine.

The suite is `tests/contextgraph/`: one valid fixture folder and one broken folder per rule
under `tests/fixtures/contextgraph/`, each paired with its exact `(rule, node)` set, and a
test that every `broken-*` folder on disk is covered.
