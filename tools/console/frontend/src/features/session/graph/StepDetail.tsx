/** One step of a walk, how it was entered, what it carried and the edges it was offered. */
import { useId, type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { useConversation, type SessionWalk, type WalkStep } from "@/lib/api/queries"
import { formatDuration } from "@/lib/format"

type StepEdge = NonNullable<WalkStep["edges"]>[number]
export type TraceRef = NonNullable<WalkStep["trace"]>

const ARROW = { next: "→", spawn: "↳" }

interface StepDetailProps {
  sessionId: string
  walk: SessionWalk
  step: WalkStep
  onPickStep: (stepId: string) => void
  onOpenTrace: (trace: TraceRef) => void
}

export function StepDetail({ sessionId, walk, step, onPickStep, onOpenTrace }: StepDetailProps) {
  const { data: conversation } = useConversation(sessionId)
  const branch = walk.branches.find((b) => b.id === step.branch_id)
  const turns = step.turns.flatMap((id) => {
    const turn = conversation?.turns.find((t) => t.message_id === id)
    return turn ? [`#${turn.index + 1}`] : []
  })
  const { trace } = step
  // The conversation can lag the walk on a live session, and only its turns can be selected.
  const traceable = conversation?.turns.some((t) => t.message_id === trace?.message_id)

  return (
    <section aria-label="Step detail" className="flex min-w-0 flex-col gap-3 text-sm">
      <h2 className="font-mono font-semibold">
        Step {step.seq} · {step.node_id}
      </h2>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        <Row label="entered">{entry(step)}</Row>
        <Row label="branch">
          {branch && branch.blocking !== null
            ? `${step.branch_id} · ${branch.blocking ? "blocking" : "non-blocking"}`
            : step.branch_id}
        </Row>
        <Row label="status">{step.id === walk.current_step_id ? "current" : step.status}</Row>
        {!step.payload && step.outcome && <Row label="outcome">{step.outcome}</Row>}
        <Row label="turns">{turns.join(", ") || "none"}</Row>
        <Row label="time open">{timeOpen(step)}</Row>
      </dl>
      {trace && (
        <Button variant="outline" size="sm" className="self-start" disabled={!traceable} onClick={() => onOpenTrace(trace)}>
          Open in Trace
        </Button>
      )}
      {step.payload ? (
        <Payload walk={walk} step={step} payload={step.payload} />
      ) : (
        <p className="text-xs text-muted-foreground">not exported at this telemetry level</p>
      )}
      <Block title="Edges out">
        {step.edges === null ? (
          <Muted>
            {walk.definition_held
              ? "The session's latest graph version does not have this node."
              : "The console does not store the definition of this version."}
          </Muted>
        ) : step.edges.length === 0 ? (
          <Muted>none</Muted>
        ) : (
          <ul className="flex flex-col gap-1 text-xs">
            {step.edges.map((edge) => (
              <Edge key={`${edge.type} ${edge.target}`} walk={walk} edge={edge} onPickStep={onPickStep} />
            ))}
          </ul>
        )}
      </Block>
    </section>
  )
}

function Payload({ walk, step, payload }: { walk: SessionWalk; step: WalkStep; payload: NonNullable<WalkStep["payload"]> }) {
  const { received, received_note, values, report, report_note } = payload
  const holder = walk.steps.find((s) => s.id === walk.branches.find((b) => b.id === step.branch_id)?.report_to)
  const outcome = [step.outcome, holder && `to step ${holder.seq} (${holder.node_id})`].filter(Boolean).join(", ")

  return (
    <>
      <Block title="Received">
        {Object.keys(received).length > 0 && <Json value={received} />}
        {received_note && <p className="text-xs whitespace-pre-wrap">{received_note}</p>}
        {Object.keys(received).length === 0 && !received_note && <Muted>nothing received</Muted>}
      </Block>
      <Block title="Values written">
        {Object.keys(values).length > 0 ? <Json value={values} /> : <Muted>none</Muted>}
      </Block>
      {(report || report_note || step.outcome) && (
        <Block title="Report">
          {outcome && <p className="text-xs">{outcome}</p>}
          {report && <Json value={report} />}
          {report_note && <p className="text-xs whitespace-pre-wrap">{report_note}</p>}
        </Block>
      )}
    </>
  )
}

function Edge({ walk, edge, onPickStep }: { walk: SessionWalk; edge: StepEdge; onPickStep: (stepId: string) => void }) {
  const name = `${ARROW[edge.type]} ${edge.target}`
  return (
    <li aria-label={name} className="flex flex-wrap items-baseline gap-x-2">
      <span className="font-mono">{name}</span>
      <span className="text-muted-foreground">{edgeState(edge)}</span>
      {walk.steps
        .filter((s) => edge.steps.includes(s.id))
        .map((s) => (
          <Button key={s.id} variant="link" size="xs" className="h-auto px-0" onClick={() => onPickStep(s.id)}>
            step {s.seq}
          </Button>
        ))}
    </li>
  )
}

function edgeState({ state, fact, value }: StepEdge): string {
  if (state === "unknown") return "condition not readable from the facts"
  if (state !== "closed") return state
  return `closed: ${fact} was ${value === null ? "not set" : JSON.stringify(value)}`
}

function entry(step: WalkStep): string {
  if (step.via === "start") return "start"
  return `${step.entered_from_node ?? "unknown"} ${ARROW[step.via]} ${step.node_id}`
}

/** How long the step was open, an unclosed one up to now. */
function timeOpen(step: WalkStep): string {
  const end = step.closed_at === null ? Date.now() : Date.parse(step.closed_at)
  return formatDuration(end - Date.parse(step.opened_at))
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 font-mono break-words">{children}</dd>
    </>
  )
}

function Block({ title, children }: { title: string; children: ReactNode }) {
  const id = useId()
  return (
    <section aria-labelledby={id} className="flex flex-col gap-1">
      <h3 id={id} className="text-xs font-medium text-muted-foreground">
        {title}
      </h3>
      {children}
    </section>
  )
}

const Muted = ({ children }: { children: ReactNode }) => <p className="text-xs text-muted-foreground">{children}</p>

const Json = ({ value }: { value: unknown }) => (
  <pre className="overflow-x-auto rounded-md bg-muted p-2 font-mono text-xs">{JSON.stringify(value, null, 2)}</pre>
)
