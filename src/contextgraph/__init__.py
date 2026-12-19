"""The context graph, its nodes, their edges, and the checks a graph passes at boot.

It imports nothing from the app or pydantic-ai, and nothing in the app uses it yet.

Terms.

Graph. Every node and edge of the app, one node per Python file in a folder. A
  `_*.py` file is a helper, not a node, importable by its bare stem from node files.
Node. A base context that works like a function. It `accepts` fields, may `write`
  keys its tools record, and has an optional `report` shape, which marks that it may
  end a side branch. Kind is interactive (model with the user), autonomous (model
  alone) or job (code, no model, `run` is an opaque reference to its code the engine
  never calls). An interactive or autonomous node has a `tier` (fast, standard or
  frontier), the capability of model it asks for, standard by default.
Entry. A node mark. A session starts at an entry the caller names.
Edge. Declared on the source by target id. `next` is a handover: the step closes and
  the next node gets exactly the fields it accepts, nothing comes back. `spawn` is a
  call: the step stays open, the callee gets its brief and the caller gets one report
  of the shape the edge declares, from whichever node ends the called branch. A call
  is blocking (the caller's `next` waits) or not. A condition is a function
  `(StepView, Facts)`, and the edge is available only while it holds.
Step. A node plus the context passed to it, with its own thread, which lives in the
  engine's thread store, not in the state. It knows what it received, the values its
  own tools recorded under its node's `writes` keys, and its calls: per callee node
  id, the newest call's outcome (pending, done, failed or cancelled) and, when done,
  the report fields. The same node can get several steps. Steps are never reopened,
  and a loop starts a fresh step with only its handover.
Branch. A chain of steps joined by `next`. The main branch only visits interactive
  nodes and never finishes. A side branch starts at a spawn, has no depth limit (it
  can spawn more) and ends with exactly one report.
Handle. A non-blocking call returns one. A handover can pass it on in a field typed
  `Handle[R]`, `R` the report shape it delivers, and the report then lands on the
  step that holds it. A blocking call's report lands on the spawning step. When a step
  closes and a handle it holds was not passed on, the call is cancelled.
There is no state shared between steps and no project state: conditions read project
facts through the engine's fact provider, fresh on every access.

Known deviations, revisited when state gets tables: `Node.tools` and `Job.run` accept
arbitrary objects, and the frozen state models hold dicts only the engine mutates.
"""

from contextgraph.errors import GraphError, Refusal, Refused, Rule, Violation
from contextgraph.facts import FactProvider, Facts
from contextgraph.graph import Graph, load_graph
from contextgraph.nodes import (
    Autonomous,
    Condition,
    Fields,
    Handle,
    Interactive,
    Job,
    Next,
    Node,
    NodeKind,
    Spawn,
    Tier,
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
from contextgraph.threads import InMemoryThreads, ThreadStore
from contextgraph.view import CallStatus, CallView, StepView

__all__ = [
    "Autonomous",
    "Available",
    "Branch",
    "CallStatus",
    "CallView",
    "Condition",
    "Engine",
    "FactProvider",
    "Facts",
    "Fields",
    "Graph",
    "GraphError",
    "Handle",
    "InMemoryStore",
    "InMemoryThreads",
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
    "StepView",
    "ThreadStore",
    "Tier",
    "Via",
    "Violation",
    "WaitFor",
    "load_graph",
]
