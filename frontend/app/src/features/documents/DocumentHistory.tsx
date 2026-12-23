/** A document's author, the chat it came from and its versions, newest first, with Restore. */
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { PropertyList, PropertyRow } from "@/components/property-list"
import { DateTime } from "@/components/date-time"
import { toast, useDocumentVersions, useRestoreDocument } from "@/lib/api/queries"
import type { DocumentVersion } from "@/lib/api/types"
import { requestMessageFocus } from "@/features/assistant"

const MUTED = "text-xs text-muted-foreground"

const authorOf = (v: DocumentVersion) =>
  v.author?.username ?? (v.by_assistant ? "The assistant" : "Unknown")

const authorLine = (v: DocumentVersion) =>
  authorOf(v) + (v.by_assistant && v.author ? " with the assistant" : "")

function Origin({
  projectId,
  version,
  onOpened,
}: {
  projectId: string
  version: DocumentVersion
  onOpened?: () => void
}) {
  const chat = version.chat
  if (!chat) return null
  const label = `from a chat by ${chat.by}`
  // The backend blanks the ids for anyone but the conversation's owner.
  const { session_id: sessionId, message_id: messageId } = chat
  if (!sessionId || !messageId)
    return (
      <div className="truncate text-muted-foreground" title={label}>
        {label}
      </div>
    )
  return (
    <button
      type="button"
      title={label}
      className="block max-w-full truncate text-muted-foreground underline underline-offset-2 hover:text-foreground"
      onClick={() => {
        requestMessageFocus(projectId, sessionId, messageId)
        onOpened?.()
      }}
    >
      {label}
    </button>
  )
}

export function DocumentHistory({
  projectId,
  documentId,
  canRestore,
  beforeRestore,
  onOriginOpened,
}: {
  projectId: string
  documentId: string
  canRestore: boolean
  /** Runs before a restore, resolving false when the restore must not go ahead. */
  beforeRestore?: () => Promise<boolean>
  /** Called after the origin link opened the chat, so a modal host can step aside. */
  onOriginOpened?: () => void
}) {
  const { data: versions, isError } = useDocumentVersions(projectId, documentId, {
    throwOnError: false,
  })
  const restore = useRestoreDocument()
  const [preparing, setPreparing] = useState(false)

  if (!versions) return isError ? <p className={MUTED}>History could not be loaded</p> : null
  if (versions.length === 0) return null
  const current = versions.reduce((a, b) => (b.number > a.number ? b : a))
  const busy = preparing || restore.isPending

  const onRestore = async (number: number) => {
    setPreparing(true)
    try {
      if (beforeRestore && !(await beforeRestore())) {
        toast.warning("Restore cancelled: your latest edit is not saved yet.")
        return
      }
      restore.mutate({ projectId, id: documentId, number })
    } finally {
      setPreparing(false)
    }
  }

  return (
    <div data-slot="document-history" className="flex flex-col gap-2 text-xs">
      <PropertyList>
        <PropertyRow label="Author">
          <div className="truncate" title={authorLine(current)}>
            {authorLine(current)}
          </div>
          <Origin projectId={projectId} version={current} onOpened={onOriginOpened} />
        </PropertyRow>
      </PropertyList>
      <ul className="flex flex-col gap-2" aria-label="Versions">
        {[...versions]
          .sort((a, b) => b.number - a.number)
          .map((v) => (
            <li key={v.number} className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div>
                  <span className="font-medium">Version {v.number}</span>
                  {v.number === current.number && (
                    <span className="text-muted-foreground"> (current)</span>
                  )}
                </div>
                <div className="truncate text-muted-foreground" title={authorLine(v)}>
                  {authorLine(v)}
                </div>
                <div className="text-muted-foreground">
                  <DateTime value={v.created_at} />
                </div>
                {v.number !== current.number && (
                  <Origin projectId={projectId} version={v} onOpened={onOriginOpened} />
                )}
              </div>
              {canRestore && v.number !== current.number && (
                <Button
                  variant="outline"
                  size="xs"
                  disabled={busy}
                  onClick={() => void onRestore(v.number)}
                >
                  Restore
                </Button>
              )}
            </li>
          ))}
      </ul>
    </div>
  )
}
