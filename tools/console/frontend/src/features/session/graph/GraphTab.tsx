/** The session page's Graph tab, the walk as lanes above the selected step's detail and map. */
import { GraphMap } from "@/components/graph/GraphMap"
import { edgeKey, layoutGraph } from "@/components/graph/layout"
import { ErrorState } from "@/components/states"
import { useGraphDefinition, useWalk, type SessionWalk, type WalkStep } from "@/lib/api/queries"
import { Lanes } from "./Lanes"
import { StepDetail, type TraceRef } from "./StepDetail"

const MISSING = {
  no_graph_attributes:
    "This session's spans carry no graph data. It was recorded before the app exported its walk.",
  no_spans: "No spans yet.",
}

type GraphTabProps = {
  sessionId: string
  /** The step the user picked, held by the page because this tab unmounts when it is left. */
  pickedStepId: string | undefined
  onPickStep: (stepId: string) => void
  onOpenTrace: (trace: TraceRef) => void
}

export function GraphTab({ sessionId, pickedStepId, onPickStep, onOpenTrace }: GraphTabProps) {
  const { data: walk, error, refetch } = useWalk(sessionId)

  if (error && !walk) return <ErrorState error={error} refetch={refetch} />
  if (!walk) return <p className="p-4 text-sm text-muted-foreground">Loading walk…</p>
  if (walk.missing) return <p className="p-4 text-sm text-muted-foreground">{MISSING[walk.missing]}</p>

  // Until a step is picked, the selection follows the live session.
  const selected =
    walk.steps.find((s) => s.id === pickedStepId) ??
    walk.steps.find((s) => s.id === walk.current_step_id) ??
    walk.steps.at(-1)

  return (
    <div className="flex h-full min-h-0 flex-col gap-2 overflow-auto p-4">
      {/* The floor fits five lanes and a scrollbar. */}
      <div className="flex max-h-[max(45%,360px)] shrink-0 flex-col">
        <Lanes walk={walk} selectedStepId={selected?.id} onSelectStep={onPickStep} />
      </div>
      <p className="mb-2 shrink-0 text-xs text-muted-foreground">
        Time is compressed: order is kept, bar length is not proportional to duration.
      </p>
      {selected && (
        <div className="flex shrink-0 flex-wrap items-start gap-4">
          <div className="min-w-0 flex-[1_1_18rem]">
            <StepDetail
              sessionId={sessionId}
              walk={walk}
              step={selected}
              onPickStep={onPickStep}
              onOpenTrace={onOpenTrace}
            />
          </div>
          <StepMap walk={walk} selected={selected} onPickStep={onPickStep} />
        </div>
      )}
    </div>
  )
}

interface StepMapProps {
  walk: SessionWalk
  selected: WalkStep
  onPickStep: (stepId: string) => void
}

/** The walk drawn onto its definition version, nothing while the console does not hold it. */
function StepMap({ walk, selected, onPickStep }: StepMapProps) {
  const {
    data: definition,
    error,
    refetch,
  } = useGraphDefinition(walk.definition_held ? (walk.definition_hash ?? undefined) : undefined)
  if (!definition && !error) return null

  const entryEdge = (step: WalkStep) =>
    step.entered_from_node === null ? undefined : edgeKey(step.entered_from_node, step.node_id, step.via)

  // A fixed size keeps the labels readable, so the map wraps or scrolls instead of shrinking.
  const width = definition && layoutGraph(definition).width

  return (
    <section
      aria-label="Where this step sits in the graph"
      className="flex max-w-full min-w-0 flex-col gap-1"
      style={{ flex: `1 1 ${width ?? 0}px` }}
    >
      <h3 className="text-xs font-medium text-muted-foreground">Where this step sits in the graph</h3>
      {!definition ? (
        <ErrorState error={error} refetch={refetch} />
      ) : (
        <GraphMap
          definition={definition}
          selectedNode={selected.node_id}
          onSelectNode={(nodeId) => {
            const latest = walk.steps.findLast((s) => s.node_id === nodeId)
            if (latest) onPickStep(latest.id)
          }}
          overlay={{
            takenEdges: new Set(walk.steps.flatMap((s) => entryEdge(s) ?? [])),
            visitedNodes: new Set(walk.steps.map((s) => s.node_id)),
            currentNode: walk.steps.find((s) => s.id === walk.current_step_id)?.node_id,
            hotEdge: entryEdge(selected),
          }}
        />
      )}
    </section>
  )
}
