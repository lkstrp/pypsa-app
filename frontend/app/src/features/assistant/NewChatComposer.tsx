import { useState, type ReactNode } from "react"
import { PromptInput } from "./PromptInput"
import type { OutgoingMessage } from "@/lib/api/queries"
import { useAuth } from "@/lib/stores/auth"
import { cn } from "@/lib/utils"
import { clearChatDraft, newChatDraftKey, peekChatDraft, stashChatDraft } from "./drafts"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { useRequestedMessage } from "./sessions"
import { useStartChat, type StartChat } from "./start-chat"

/**
 * The no-session composer, whose first send creates the session (see `useStartChat`).
 * `hero` is the blank state: a centred column with the heading and the footer. `chat` is a
 * starter the caller owns, so its state outlives a remount of the composer.
 */
export function NewChatComposer({
  projectId,
  hero = false,
  onStarted,
  chat,
  footer,
}: {
  projectId?: string
  hero?: boolean
  onStarted?: (projectId: string) => void
  chat?: StartChat
  /** Shown under the composer in the hero. */
  footer?: ReactNode
}) {
  const { agent, mode } = useAuth()
  // Until the version loads, `agent` is only a default, so the composer stays usable.
  const noWorkingModel = mode !== "loading" && agent === "unconfigured"
  const draftKey = projectId ? newChatDraftKey(projectId) : undefined
  const [input, setInput] = useState(() => (draftKey && peekChatDraft(draftKey)) || "")
  const changeInput = (text: string) => {
    setInput(text)
    if (draftKey) stashChatDraft(draftKey, text)
  }
  const own = useStartChat(projectId)
  const { start, sending } = chat ?? own

  /** True once the session exists. */
  const startAndNotify = async (message: Omit<OutgoingMessage, "context">) => {
    const landed = await start(message)
    if (landed) onStarted?.(landed)
    return landed !== undefined
  }

  const submit = async (message: Omit<OutgoingMessage, "context">) => {
    if (!(await startAndNotify(message))) return
    setInput("")
    if (draftKey) clearChatDraft(draftKey)
  }

  // A requested message leaves the typed input alone.
  useRequestedMessage(
    projectId ?? "",
    Boolean(projectId) && !sending && !noWorkingModel,
    (text) => void startAndNotify({ content: text }),
  )

  const composer = (
    <PromptInput
      className="w-full"
      value={input}
      onChange={changeInput}
      onSubmit={submit}
      status="ready"
      onStop={() => {}}
      autoFocus={hero}
      disabled={sending || noWorkingModel}
      placeholder={
        noWorkingModel
          ? "No working model yet"
          : hero
            ? "Describe a question or a scenario…"
            : "Ask about your networks…"
      }
      hint={
        noWorkingModel ? (
          <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
        ) : undefined
      }
    />
  )

  // One tree for both layouts, so the textarea survives the project turning from fresh to filled.
  return (
    <div
      className={cn(
        "flex min-h-0 min-w-0 flex-1 flex-col",
        hero
          ? "items-center overflow-y-auto px-4 py-8"
          : "justify-end gap-2 px-2 pt-1.5 pb-2 md:px-3.5",
      )}
    >
      <div className={cn("flex w-full flex-col", hero ? "my-auto max-w-160 gap-6" : "gap-2")}>
        {hero ? (
          <h1 className="text-center text-hero font-semibold">What do you want to model?</h1>
        ) : (
          <p className="px-1 md:pl-0 text-sm text-muted-foreground">What should we look at?</p>
        )}
        {composer}
        {hero && footer}
      </div>
    </div>
  )
}
