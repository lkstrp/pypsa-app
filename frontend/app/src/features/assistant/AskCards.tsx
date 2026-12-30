import { useContext, useId, useState, type KeyboardEvent, type ReactNode } from "react"
import {
  AskContext,
  fieldValue,
  freeText,
  isPicked,
  toAnswers,
  withFreeText,
  type BatchState,
} from "./ask"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { ChoiceMark } from "@/components/ui/choice-mark"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { EmbedCard } from "@/components/embed-card"
import type { Question } from "@/lib/api/types"
import { cn } from "@/lib/utils"

type Choice = Extract<Question, { kind: "choice" }>
type NumberQ = Extract<Question, { kind: "number" }>
type TextQ = Extract<Question, { kind: "text" }>

/** The one card of a batch, its questions as hairline-divided rows. */
export function AskCards({ messageId, questions }: { messageId: string; questions: Question[] }) {
  const ctx = useContext(AskContext)
  const state: BatchState = ctx.states.get(messageId) ?? "stale"
  const sole = state === "live" && questions.length === 1
  const batch = state === "live" && questions.length > 1
  const picked = questions.filter((q) => isPicked(q, ctx.picks[q.id])).length
  const sendable = picked >= 1 || ctx.hasText

  return (
    <EmbedCard
      data-testid="ask-cards"
      className={cn(
        "flex flex-col divide-y overflow-hidden",
        (state === "drawn" || state === "stale") && "opacity-60",
      )}
    >
      {batch && (
        <div className="flex items-center justify-between gap-2 px-3 py-1.5 text-caption text-muted-foreground">
          <span>{questions.length} questions</span>
          <span>
            {picked} of {questions.length} answered
          </span>
        </div>
      )}
      {questions.map((q) => (
        <AskRow key={q.id} question={q} state={state} sole={sole} />
      ))}
      {batch && (
        <div className="flex items-center justify-between gap-2 px-3 py-1.5 text-xs text-muted-foreground">
          <span>Leave what you do not know</span>
          <Button
            size="sm"
            className="max-md:min-h-11"
            aria-label="Send answers"
            disabled={!sendable || ctx.busy}
            onClick={() =>
              ctx.send(toAnswers(questions, ctx.picks, { ownOnly: false }), { withText: true })
            }
          >
            Send
          </Button>
        </div>
      )}
    </EmbedCard>
  )
}

function AskRow({
  question: q,
  state,
  sole,
}: {
  question: Question
  state: BatchState
  sole: boolean
}) {
  const ctx = useContext(AskContext)
  const live = state === "live" && !ctx.busy
  const values =
    state === "answered" ? (ctx.answers.get(q.id) ?? []) : (ctx.picks[q.id]?.values ?? [])
  const setPick = (next: string[]) => ctx.setPick(q.id, next)
  const sendSole = (next: string[]) =>
    ctx.send(toAnswers([q], { [q.id]: { values: next, touched: true } }, { ownOnly: false }))
  const body = { q, values, live, setPick, sole: sole && live, sendSole }
  return (
    <div className="flex flex-col gap-2 px-3 py-2.5">
      <div className="flex flex-col gap-0.5">
        <div className="text-sm font-medium text-foreground">{q.question}</div>
        {q.hint && <div className="text-xs text-muted-foreground">{q.hint}</div>}
      </div>
      {/* Keyed by state, so an answered card shows the stored answer over text typed while live. */}
      {q.kind === "choice" && <ChoiceBody key={state} {...body} q={q} />}
      {q.kind === "number" && <NumberBody key={state} {...body} q={q} />}
      {q.kind === "text" && <TextBody key={state} {...body} q={q} />}
    </div>
  )
}

interface BodyProps<T extends Question> {
  q: T
  values: string[]
  live: boolean
  setPick: (values: string[]) => void
  sole: boolean
  sendSole: (values: string[]) => void
}

const rowClass =
  "flex w-full items-start gap-2 px-2 py-1.5 text-left text-sm max-md:min-h-11 max-md:items-center focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"

/** An offered answer: a radio or checkbox button with mark, label, detail and badge. */
function AnswerRow({
  on,
  multiple,
  live,
  onClick,
  label,
  detail,
  recommended,
  name,
}: {
  on: boolean
  multiple: boolean
  live: boolean
  onClick: () => void
  label: ReactNode
  detail?: string | null
  recommended?: boolean
  name?: string
}) {
  return (
    <button
      type="button"
      role={multiple ? "checkbox" : "radio"}
      aria-checked={on}
      aria-label={name}
      disabled={!live}
      onClick={onClick}
      className={rowClass}
    >
      <ChoiceMark checked={on} multiple={multiple} className="mt-0.5 max-md:mt-0" />
      <span className="flex min-w-0 flex-col">
        <span className="text-foreground">{label}</span>
        {detail && <span className="text-xs text-muted-foreground">{detail}</span>}
      </span>
      {recommended && (
        <Badge variant="success" className="ml-auto">
          Recommended
        </Badge>
      )}
    </button>
  )
}

/**
 * The last row of a list, holding the user's own answer. `markHeight` is the first field's
 * height, so the mark lines up with it at every width.
 */
function FreeRow({
  on,
  multiple,
  markHeight = "h-7",
  children,
}: {
  on: boolean
  multiple: boolean
  markHeight?: string
  children: ReactNode
}) {
  return (
    <div className="flex w-full items-start gap-2 px-2 py-1">
      <span className={cn("flex items-center max-md:h-11", markHeight)}>
        <ChoiceMark checked={on} multiple={multiple} />
      </span>
      {children}
    </div>
  )
}

function Continue({ disabled, onClick }: { disabled: boolean; onClick: () => void }) {
  return (
    <div className="flex justify-end">
      <Button size="xs" className="max-md:min-h-11" disabled={disabled} onClick={onClick}>
        Continue
      </Button>
    </div>
  )
}

/** Marks a filled field, whose value stays legible once the card is disabled. */
const kept = (value: string) => (value === "" ? undefined : true)

/** Enter sends a sole question from its free row once it is picked. */
const enterSends =
  (ready: boolean, send: () => void, multiline = false) =>
  (e: KeyboardEvent) => {
    if (e.key !== "Enter" || (multiline && e.shiftKey) || e.nativeEvent.isComposing) return
    e.preventDefault()
    if (ready) send()
  }

/** The typed answer, kept apart from the pick so text that spells an offered value stays text. */
function useOwnAnswer(
  q: Choice | TextQ,
  values: string[],
  setPick: (values: string[]) => void,
): {
  text: string
  /** Whether the text counts as an answer, which blank text does not. */
  held: boolean
  isOn: (value: string) => boolean
  edit: (text: string) => void
  choose: (value: string) => void
} {
  const [text, setText] = useState(() => freeText(q, values))
  const multiple = q.kind === "choice" && q.multiple
  const held = text.trim() !== ""
  // `withFreeText` puts the text last, so an equal value before it is a ticked option.
  const textAt = held ? values.lastIndexOf(text) : -1
  const ticked = values.filter((_, i) => i !== textAt)
  return {
    text,
    held,
    isOn: (value) => (multiple || !held) && ticked.includes(value),
    edit: (next) => {
      setText(next)
      setPick(withFreeText(q, ticked, next))
    },
    choose: (value) => {
      if (multiple) {
        const next = ticked.includes(value) ? ticked.filter((v) => v !== value) : [...ticked, value]
        setPick(withFreeText(q, next, text))
      } else {
        // A click wins over text typed before it.
        setText("")
        setPick([value])
      }
    },
  }
}

function ChoiceBody({ q, values, live, setPick, sole, sendSole }: BodyProps<Choice>) {
  const own = useOwnAnswer(q, values, setPick)
  const choose = (value: string) => {
    own.choose(value)
    if (sole && !q.multiple) sendSole([value])
  }
  const ready = isPicked(q, { values, touched: true })
  return (
    <>
      <div
        role={q.multiple ? "group" : "radiogroup"}
        aria-label={q.question}
        className="flex flex-col"
      >
        {q.options.map((o) => (
          <AnswerRow
            key={o.value}
            on={own.isOn(o.value)}
            multiple={q.multiple}
            live={live}
            onClick={() => choose(o.value)}
            label={o.label}
            detail={o.detail}
            recommended={o.default}
          />
        ))}
        <FreeRow on={own.held} multiple={q.multiple}>
          <Input
            placeholder="Other…"
            aria-label={`Other answer to ${q.question}`}
            className="max-md:h-11 data-kept:disabled:opacity-100"
            data-kept={kept(own.text)}
            disabled={!live}
            value={own.text}
            onChange={(e) => own.edit(e.target.value)}
            onKeyDown={sole ? enterSends(ready, () => sendSole(values)) : undefined}
          />
        </FreeRow>
      </div>
      {sole && (q.multiple || ready) && (
        <Continue disabled={!ready} onClick={() => sendSole(values)} />
      )}
    </>
  )
}

function TextBody({ q, values, live, setPick, sole, sendSole }: BodyProps<TextQ>) {
  const own = useOwnAnswer(q, values, setPick)
  const ready = isPicked(q, { values, touched: true })
  return (
    <>
      <div
        role={(q.readings ?? []).length > 0 ? "radiogroup" : "group"}
        aria-label={q.question}
        className="flex flex-col"
      >
        {(q.readings ?? []).map((r) => (
          <AnswerRow
            key={r}
            on={own.isOn(r)}
            multiple={false}
            live={live}
            onClick={() => own.choose(r)}
            label={r}
          />
        ))}
        {/* A one-line textarea is 38px tall. */}
        <FreeRow on={own.held} multiple={false} markHeight="h-9.5">
          <Textarea
            rows={1}
            placeholder="Your own answer…"
            aria-label={`Your own answer to ${q.question}`}
            className="min-h-0 resize-none max-md:min-h-11 data-kept:disabled:opacity-100"
            data-kept={kept(own.text)}
            disabled={!live}
            value={own.text}
            onChange={(e) => own.edit(e.target.value)}
            onKeyDown={sole ? enterSends(ready, () => sendSole(values), true) : undefined}
          />
        </FreeRow>
      </div>
      {sole && <Continue disabled={!ready} onClick={() => sendSole(values)} />}
    </>
  )
}

function NumberBody({ q, values, live, setPick, sole, sendSole }: BodyProps<NumberQ>) {
  const baseId = useId()
  const fields = q.fields ?? []
  const unit = q.unit ? (
    <span className="shrink-0 text-xs whitespace-nowrap text-muted-foreground">{q.unit}</span>
  ) : null
  // Typed text is kept as typed, only numbers reach the pick.
  const [typed, setTyped] = useState<Record<string, string>>({})
  const slots = fields.length > 0 ? fields.map((f) => f.name) : [""]
  const valueOf = (name: string): string => {
    if (name in typed) return typed[name]
    const v = values.find((x) => (name ? x.startsWith(`${name}=`) : true))
    return v ? (name ? v.slice(name.length + 1) : v) : ""
  }
  const edit = (name: string, text: string) => {
    const next = { ...typed, [name]: text }
    setTyped(next)
    const wire = (n: string) => (n ? fieldValue(n, next[n] ?? valueOf(n)) : (next[n] ?? valueOf(n)))
    const ready = slots.filter((n) => {
      const t = n in next ? next[n] : valueOf(n)
      return t.trim() !== "" && Number.isFinite(Number(t))
    })
    setPick(ready.map(wire))
  }
  const preset = (value: number) => {
    // A click wins over text typed before it.
    setTyped(({ [""]: _lone, ...rest }) => rest)
    setPick([String(value)])
  }
  const complete = isPicked(q, { values, touched: true })
  const presets = q.presets ?? []
  // Typed text means the user typed the value, even when it equals a preset.
  const onPreset = (value: number) =>
    fields.length === 0 && !typed[""] && values[0] === String(value)
  const presetPicked = presets.some((p) => onPreset(p.value))
  return (
    <>
      <div
        role={presets.length > 0 ? "radiogroup" : "group"}
        aria-label={q.question}
        className="flex flex-col"
      >
        {presets.map((p) => (
          <AnswerRow
            key={p.value}
            on={onPreset(p.value)}
            multiple={false}
            live={live}
            onClick={() => preset(p.value)}
            name={[p.value, q.unit, p.tag].filter(Boolean).join(" ")}
            label={
              <>
                {p.value}
                {q.unit && <span className="text-muted-foreground"> {q.unit}</span>}
                {p.tag && <span className="text-muted-foreground"> · {p.tag}</span>}
              </>
            }
          />
        ))}
        <FreeRow on={complete && !presetPicked} multiple={false}>
          <div className="flex min-w-0 flex-1 flex-col gap-1.5">
            {(fields.length > 0 ? fields : [{ name: "", label: q.question }]).map((f) => (
              <div key={f.name} className="flex items-center gap-2 text-sm">
                {fields.length > 0 && (
                  <Label
                    htmlFor={`${baseId}-${f.name}`}
                    className="w-20 shrink-0 text-muted-foreground"
                  >
                    {f.label}
                  </Label>
                )}
                <Input
                  id={`${baseId}-${f.name}`}
                  type="number"
                  inputMode="decimal"
                  aria-label={fields.length > 0 ? undefined : f.label}
                  className="max-w-32 flex-1 max-md:h-11 data-kept:disabled:opacity-100"
                  data-kept={kept(presetPicked ? "" : valueOf(f.name))}
                  disabled={!live}
                  value={presetPicked ? "" : valueOf(f.name)}
                  onChange={(e) => edit(f.name, e.target.value)}
                  onKeyDown={sole ? enterSends(complete, () => sendSole(values)) : undefined}
                />
                {unit}
              </div>
            ))}
          </div>
        </FreeRow>
      </div>
      {sole && <Continue disabled={!complete} onClick={() => sendSole(values)} />}
    </>
  )
}
