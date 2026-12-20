/** Four segments for scoping, bundle, run and results, filled up to the furthest stage a session reached. */
const STAGES = ["scoping", "bundle", "run", "results"] as const

export type Stage = (typeof STAGES)[number]

export function StageBar({ stage }: { stage: Stage | null }) {
  const reached = stage ? STAGES.indexOf(stage) + 1 : 0
  return (
    <div role="img" aria-label={stage ? `Stage reached: ${stage}` : "No stage reached"} className="flex items-center gap-1.5">
      <div className="flex gap-0.5">
        {STAGES.map((name, i) => (
          <span key={name} className={`h-1.5 w-4 rounded-sm ${i < reached ? "bg-primary" : "bg-muted"}`} />
        ))}
      </div>
      <span className="text-xs text-muted-foreground">{stage ?? "–"}</span>
    </div>
  )
}
