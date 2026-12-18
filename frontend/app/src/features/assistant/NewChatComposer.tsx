import { useEffect, useState } from "react"
import { PromptInput } from "./PromptInput"
import type { OutgoingMessage } from "@/lib/api/queries"
import { useAuth } from "@/lib/stores/auth"
import { clearChatDraft, newChatDraftKey, peekChatDraft, stashChatDraft } from "./drafts"
import { ModelPicker } from "./ModelPicker"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { useRequestedMessage } from "./sessions"
import { useStartChat } from "./start-chat"

/** The no-session composer, whose first send creates the session (see `useStartChat`). */
export function NewChatComposer({
  projectId,
  onStarted,
  onSendingChange,
}: {
  projectId?: string
  onStarted?: (projectId: string) => void
  onSendingChange?: (sending: boolean) => void
}) {
  const { agentModels, agent, mode } = useAuth()
  // Until the version loads, `agent` is only a default, so the composer stays usable.
  const noWorkingModel = mode !== "loading" && agent === "unconfigured"
  // The zero-projects landing has no project to key a draft under, so it keeps none.
  const draftKey = projectId ? newChatDraftKey(projectId) : undefined
  const [input, setInput] = useState(() => (draftKey && peekChatDraft(draftKey)) || "")
  const changeInput = (text: string) => {
    setInput(text)
    if (draftKey) stashChatDraft(draftKey, text)
  }
  const [pendingModel, setPendingModel] = useState<string | null>(null)
  const { start, sending } = useStartChat(projectId)
  useEffect(() => onSendingChange?.(sending), [sending, onSendingChange])

  /** True once the session exists. */
  const startAndNotify = async (
    message: Omit<OutgoingMessage, "context">,
    model: string | null,
  ) => {
    const landed = await start(message, model, null)
    if (landed) onStarted?.(landed)
    return landed !== undefined
  }

  const submit = async (message: Omit<OutgoingMessage, "context">) => {
    const model = pendingModel && pendingModel !== agentModels[0] ? pendingModel : null
    if (!(await startAndNotify(message, model))) return
    setInput("")
    if (draftKey) clearChatDraft(draftKey)
  }

  // A requested message goes out with the default model and leaves the typed input alone.
  useRequestedMessage(
    projectId ?? "",
    Boolean(projectId) && !sending && !noWorkingModel,
    (text) => void startAndNotify({ content: text }, null),
  )

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col justify-end gap-2 px-2 pt-1.5 pb-2">
      <p className="px-1 text-sm text-ground-muted">What should we look at?</p>
      <PromptInput
        className="w-full"
        value={input}
        onChange={changeInput}
        onSubmit={submit}
        status="ready"
        onStop={() => {}}
        disabled={sending || noWorkingModel}
        placeholder={noWorkingModel ? "No working model yet" : "Ask about your networks…"}
        modelSlot={
          noWorkingModel ? undefined : (
            <ModelPicker value={pendingModel ?? agentModels[0]} onChange={setPendingModel} />
          )
        }
        hint={
          noWorkingModel ? (
            <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
          ) : undefined
        }
      />
    </div>
  )
}
