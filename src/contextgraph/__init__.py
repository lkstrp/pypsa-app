"""The context graph, its nodes, their edges, and the checks a graph passes at boot.

It imports nothing from the app or pydantic-ai, and nothing in the app uses it yet.

Terms.

Graph. Every node and edge of the app, one node per Python file in a folder. A
  `_*.py` file is a helper, not a node, importable by its bare stem from node files.
Node. A base context (instructions, tools, scope keys read and written). Kind is
  interactive (model with the user), autonomous (model alone) or job (code, no model;
  `run` is an opaque reference to its code the engine never calls).
Entry. A node mark. A session starts at an entry the caller names.
Edge. Declared on the source by target id. `next` hands the work over. `spawn`
  starts a side branch, is blocking or not, and may map report fields `into` scope
  keys of the spawning branch. A condition is a function `(scope, facts)` over the
  branch scope and the node's declared facts; the edge is available only while it holds.
Step. A node plus the context passed to it, with its own thread. The same node can
  get several steps. Steps are never reopened.
Branch. A chain of steps joined by `next`. The main branch only visits interactive
  nodes and never finishes. A side branch starts at a spawn, has no depth limit (it
  can spawn more) and ends with exactly one report.
Scope. Keyed values only a branch's own steps write. The session scope is the main
  branch's. There is no project scope: conditions read project facts through the
  engine's fact provider, fresh on every access.
Handover crosses a `next` edge, brief a `spawn` edge, and report is what a side branch
  returns (outcome done, failed or cancelled). Nothing else crosses between steps.

Known deviations, revisited when state gets tables: `Node.tools` and `Job.run` accept
arbitrary objects, the frozen state models hold dicts only the engine mutates, and
`Spawn.into` is a dict.
"""

from contextgraph.errors import GraphError, Refusal, Refused, Rule, Violation
from contextgraph.facts import FactProvider, Facts
from contextgraph.graph import Graph, load_graph
from contextgraph.nodes import (
    Autonomous,
    Condition,
    Fields,
    Interactive,
    Job,
    Next,
    Node,
    NodeKind,
    Spawn,
)
from contextgraph.session import Available, Engine, Session
from contextgraph.state import (
    Branch,
    Outcome,
    Received,
    Report,
    SessionState,
    Step,
    StepStatus,
    Via,
    WaitFor,
)
from contextgraph.store import InMemoryStore, SessionStore

__all__ = [
    "Autonomous",
    "Available",
    "Branch",
    "Condition",
    "Engine",
    "FactProvider",
    "Facts",
    "Fields",
    "Graph",
    "GraphError",
    "InMemoryStore",
    "Interactive",
    "Job",
    "Next",
    "Node",
    "NodeKind",
    "Outcome",
    "Received",
    "Refusal",
    "Refused",
    "Report",
    "Rule",
    "Session",
    "SessionState",
    "SessionStore",
    "Spawn",
    "Step",
    "StepStatus",
    "Via",
    "Violation",
    "WaitFor",
    "load_graph",
]
