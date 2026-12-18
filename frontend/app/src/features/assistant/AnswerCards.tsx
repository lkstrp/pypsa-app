import { Check } from "lucide-react"
import { useContext, type ReactNode } from "react"
import { AskContext } from "./ask"
import { EmbedCard } from "@/components/embed-card"
import { cn } from "@/lib/utils"
import type { AnswerPart, Question } from "@/lib/api/types"

/** What the user answered, as the row's value. */
function chosen(q: Question, a: AnswerPart): ReactNode {
  const { values } = a
  if (a.other) {
    const typed = values[values.length - 1]
    const picked = values.slice(0, -1)
    return q.kind === "choice" ? [...picked.map((v) => optionLabel(q, v)), typed].join(", ") : typed
  }
  if (q.kind === "choice") return values.map((v) => optionLabel(q, v)).join(", ")
  if (q.kind === "number") {
    const unit = q.unit ? ` ${q.unit}` : ""
    const fields = q.fields ?? []
    const amount = (n: string) => <span className="whitespace-nowrap">{`${n}${unit}`}</span>
    if (fields.length === 0) {
      return values.map((v, i) => <div key={i}>{amount(v)}</div>)
    }
    return values.map((v) => {
      const [name, num] = v.split("=")
      const label = fields.find((f) => f.name === name)?.label ?? name
      return (
        <div key={name}>
          {label}: {amount(num)}
        </div>
      )
    })
  }
  return values.join(", ")
}

function optionLabel(q: Extract<Question, { kind: "choice" }>, value: string): string {
  return q.options.find((o) => o.value === value)?.label ?? value
}

/** One card of a user row's answers, a row per question in batch order. */
export function AnswerCards({ answers }: { answers: AnswerPart[] }) {
  const { questions } = useContext(AskContext)
  return (
    <EmbedCard
      data-testid="answer-cards"
      className="flex w-fit max-w-11/12 flex-col divide-y self-end overflow-hidden"
    >
      {answers.map((a) => {
        const q = questions.get(a.question_id)
        const skipped = a.values.length === 0
        return (
          <div key={a.question_id} className="flex items-start gap-2 px-3 py-2 text-sm">
            <Check
              className={cn(
                "mt-0.5 size-3.5 shrink-0",
                skipped ? "text-muted-foreground" : "text-success",
              )}
            />
            <div className="min-w-0">
              {q && <div className="text-xs text-muted-foreground">{q.question}</div>}
              {skipped ? (
                <div className="italic text-muted-foreground">skipped</div>
              ) : (
                <div className="font-medium text-foreground">
                  {q ? chosen(q, a) : a.values.join(", ")}
                </div>
              )}
            </div>
          </div>
        )
      })}
    </EmbedCard>
  )
}
