/** A session's walk as lanes over a time axis, one lane per branch and one bar per step. */
import { useId, useLayoutEffect, useRef } from "react"
import { cn } from "@/lib/utils"
import type { SessionWalk, WalkBranch, WalkStep } from "@/lib/api/queries"
import { buildScale, type Scale } from "./scale"

const LABEL_WIDTH = 176
const LANE_HEIGHT = 68
const BAR_HEIGHT = 52
const MIN_BAR_WIDTH = 44
/** Room left beside a bar scrolled into view. */
const MARGIN = 8

interface LanesProps {
  walk: SessionWalk
  selectedStepId?: string
  onSelectStep: (id: string) => void
}

export function Lanes({ walk, selectedStepId, onSelectStep }: LanesProps) {
  const scale = buildScale(walk.steps)
  const marker = useId()
  const pane = useRef<HTMLDivElement>(null)

  // A live update leaves the reader's scroll position alone.
  useLayoutEffect(() => {
    const step = walk.steps.find((s) => s.id === selectedStepId)
    if (!pane.current || !step) return
    const { left, width } = span(step, scale)
    const top = walk.branches.findIndex((b) => b.id === step.branch_id) * LANE_HEIGHT
    const { scrollLeft, scrollTop, clientWidth, clientHeight } = pane.current
    // The sticky labels cover the pane's left edge, so a bar's `left` is also the scroll that uncovers it.
    pane.current.scrollLeft = nearest(scrollLeft, left - MARGIN, LABEL_WIDTH + left + width + MARGIN - clientWidth)
    pane.current.scrollTop = nearest(scrollTop, top, top + LANE_HEIGHT - clientHeight)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedStepId])

  return (
    <div ref={pane} className="min-h-0 flex-1 overflow-auto rounded-md border border-border">
      <div className="relative min-w-full" style={{ width: LABEL_WIDTH + scale.end }}>
        {walk.branches.map((branch) => {
          const open = isOpenSide(branch)
          return (
            <div
              key={branch.id}
              role="group"
              aria-label={laneName(branch)}
              className="flex border-b border-border"
              style={{ height: LANE_HEIGHT }}
            >
              <div
                className="sticky left-0 z-10 flex shrink-0 flex-col justify-center border-r border-border bg-background px-3 text-xs"
                style={{ width: LABEL_WIDTH }}
              >
                <span className="truncate font-mono font-medium">
                  {branch.id} · {branch.node_id}
                </span>
                {branch.blocking !== null && (
                  <span className="text-muted-foreground">
                    {blockingText(branch)}
                    {open && " · open"}
                  </span>
                )}
              </div>
              <div className="relative flex-1">
                {walk.steps
                  .filter((s) => s.branch_id === branch.id)
                  .map((step) => {
                    const current = step.id === walk.current_step_id
                    const state = current ? "current" : step.status
                    const opened = clock(step.opened_at)
                    const { left, width } = span(step, scale)
                    return (
                      <button
                        key={step.id}
                        type="button"
                        aria-label={`Step ${step.seq}, ${step.node_id}, ${state}, opened ${opened}`}
                        aria-pressed={step.id === selectedStepId}
                        title={`${step.seq} · ${step.node_id}`}
                        onClick={() => onSelectStep(step.id)}
                        className={cn(
                          "absolute flex cursor-pointer flex-col justify-center overflow-hidden rounded-md border border-muted-foreground/60 bg-background px-1.5 text-left text-[11px] leading-4 outline-none",
                          "aria-pressed:bg-accent aria-pressed:border-foreground focus-visible:ring-3 focus-visible:ring-ring/50",
                          current && "border-2 border-c3 aria-pressed:border-c3",
                          open && "border-dashed",
                        )}
                        style={{ left, width, top: (LANE_HEIGHT - BAR_HEIGHT) / 2, height: BAR_HEIGHT }}
                      >
                        <span className="truncate font-mono font-medium">
                          {step.seq} · {step.node_id}
                        </span>
                        <span className={cn("truncate", current ? "text-c3" : "text-muted-foreground")}>{state}</span>
                        <span className="truncate text-muted-foreground">{opened}</span>
                      </button>
                    )
                  })}
              </div>
            </div>
          )
        })}
        <svg
          role="group"
          aria-label="Calls and reports"
          width={LABEL_WIDTH + scale.end}
          height={walk.branches.length * LANE_HEIGHT}
          className="pointer-events-none absolute top-0 left-0"
        >
          <defs>
            <marker
              id={marker}
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="8"
              markerHeight="8"
              markerUnits="userSpaceOnUse"
              orient="auto"
            >
              <path d="M0,0 L10,5 L0,10 z" className="fill-c4" />
            </marker>
          </defs>
          {arrows(walk, scale).map(({ name, from, to, dashed, label }) => (
            <g key={name} role="img" aria-label={name}>
              <path
                d={`M${from[0]},${from[1]} L${to[0]},${to[1]}`}
                fill="none"
                className="stroke-c4"
                strokeWidth={1.5}
                strokeDasharray={dashed ? "5 4" : undefined}
                markerEnd={`url(#${marker})`}
              />
              {label && (
                <text
                  x={(from[0] + to[0]) / 2 + 4}
                  y={labelBaseline((from[1] + to[1]) / 2)}
                  fontSize={10}
                  className="fill-muted-foreground stroke-background"
                  strokeWidth={3}
                  paintOrder="stroke"
                >
                  {label}
                </text>
              )}
            </g>
          ))}
        </svg>
      </div>
    </div>
  )
}

/** `current` moved as little as puts it between `min` and `max`, `max` yielding when they cross. */
const nearest = (current: number, max: number, min: number) => Math.max(0, Math.min(Math.max(current, min), max))

interface Arrow {
  name: string
  from: [number, number]
  to: [number, number]
  dashed?: boolean
  label?: string
}

/** How far into a bar an arrow meets it. */
const INSET = 8

/** Each side branch's call and report, leaving out any with an unknown end. */
function arrows(walk: SessionWalk, scale: Scale): Arrow[] {
  const lane = new Map(walk.branches.map((b, i) => [b.id, i]))
  const steps = new Map(walk.steps.map((s) => [s.id, s]))
  /** The point of `step`'s bar nearest to `x`, on its edge towards the lane of `other`. */
  const on = (step: WalkStep, x: number, other: WalkStep): [number, number] => {
    const { left, width } = span(step, scale)
    const own = lane.get(step.branch_id)!
    const towards = Math.sign(lane.get(other.branch_id)! - own)
    return [
      LABEL_WIDTH + Math.min(Math.max(x, left + INSET), left + width - INSET),
      own * LANE_HEIGHT + LANE_HEIGHT / 2 + (towards * BAR_HEIGHT) / 2,
    ]
  }

  return walk.branches.flatMap((branch) => {
    const own = walk.steps.filter((s) => s.branch_id === branch.id)
    const [first, last] = [own[0], own.at(-1)]
    if (!first || !last) return []
    const drawn: Arrow[] = []
    const spawner = steps.get(branch.spawned_from ?? "")
    if (spawner) {
      const x = scale.x(first.opened_at) + INSET
      drawn.push({
        name: `step ${spawner.seq} spawns step ${first.seq}`,
        from: on(spawner, x, first),
        to: on(first, x, spawner),
        dashed: true,
      })
    }
    const holder = steps.get(branch.report_to ?? "")
    if (holder && last.closed_at !== null) {
      const x = scale.x(last.closed_at) - INSET
      const outcome = branch.outcome ?? undefined
      drawn.push({
        name: `step ${last.seq} reports ${outcome ? `${outcome} ` : ""}to step ${holder.seq}`,
        from: on(last, x, holder),
        to: on(holder, x, last),
        label: outcome,
      })
    }
    return drawn
  })
}

/** An arrow label's baseline, lifted clear of a lane rule where its arrow's middle falls on one. */
const labelBaseline = (middle: number) => (middle % LANE_HEIGHT === 0 ? middle - 2.5 : middle + 3)

const isOpenSide = (branch: WalkBranch) => branch.blocking !== null && branch.open

const blockingText = (branch: WalkBranch) => (branch.blocking ? "blocking" : "non-blocking")

function laneName(branch: WalkBranch): string {
  return [
    `Lane ${branch.id}`,
    branch.node_id,
    branch.blocking !== null && blockingText(branch),
    isOpenSide(branch) && "open",
  ]
    .filter(Boolean)
    .join(", ")
}

/** The bar of `step` on the time axis, an unclosed one running to its end. */
function span(step: WalkStep, scale: Scale) {
  const left = scale.x(step.opened_at)
  const right = step.closed_at === null ? scale.end : scale.x(step.closed_at)
  return { left, width: Math.max(right - left - 2, MIN_BAR_WIDTH) }
}

/** `HH:MM` of an ISO timestamp, in UTC like the rest of the console. */
const clock = (time: string) => time.slice(11, 16)
