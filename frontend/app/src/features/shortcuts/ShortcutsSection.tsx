/** Settings section to rebind each shortcut: one row per id with inline refusal and conflict handling. */
import { useEffect, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { isMac } from "@/lib/keys"
import {
  bindingOf,
  conflictFor,
  DEFS,
  formatBinding,
  MODIFIER_KEYS,
  RESERVED,
  UNBOUND,
  type ShortcutId,
} from "@/lib/shortcuts/registry"
import { useBindings, useShortcutStore, useUserKey } from "@/lib/shortcuts/store"
import { shortcutGroups } from "./groups"

type Notice =
  | { id: ShortcutId; kind: "reserved" }
  | { id: ShortcutId; kind: "types" }
  | {
      id: ShortcutId
      kind: "conflict"
      binding: string
      other: ShortcutId
      reset?: boolean
    }

const EDITING_KEYS = new Set(["Tab", "Enter", "Backspace", "Delete", "Home", "End"])

/** A key that types, edits or moves in a field, so a shortcut that fires there would swallow it. */
// AltGr arrives as Ctrl+Alt and Mac Option types characters too, so both count as typing a printable key.
// Ctrl or Alt alone on a non-printing key moves or deletes by word, so only Ctrl+Alt frees it.
const typesInField = (e: KeyboardEvent) =>
  !e.metaKey &&
  (e.key.length === 1
    ? e.ctrlKey === e.altKey || (isMac && e.altKey)
    : !(e.ctrlKey && e.altKey) && (EDITING_KEYS.has(e.key) || e.key.startsWith("Arrow")))

export function ShortcutsSection() {
  const user = useUserKey()
  const bindings = useBindings()
  const overrides = useShortcutStore((s) => s.overrides[user])
  const { setBinding, reset, resetAll, setRecording } = useShortcutStore.getState()
  const live = useRef(bindings)
  live.current = bindings
  const [recordingId, setRecordingId] = useState<ShortcutId | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)

  useEffect(() => {
    if (!recordingId) return
    setRecording(true)
    const onKeyDown = (e: KeyboardEvent) => {
      if (MODIFIER_KEYS.has(e.key)) return
      // Claim the key before the dialog or the host sees it, so Esc cancels here only.
      e.preventDefault()
      e.stopPropagation()
      setRecordingId(null)
      const binding = bindingOf(e)
      if (binding === "Escape") return
      if (RESERVED.has(binding)) return setNotice({ id: recordingId, kind: "reserved" })
      if (typesInField(e) && DEFS[recordingId].contexts.some((c) => c !== "outside")) {
        return setNotice({ id: recordingId, kind: "types" })
      }
      // Tab moves the focus everywhere (Option+Tab in Safari), so no shortcut may take it.
      if (/^(Alt\+)?(Shift\+)?Tab$/.test(binding)) {
        return setNotice({ id: recordingId, kind: "reserved" })
      }
      if (binding === live.current[recordingId]) return
      const other = conflictFor(live.current, recordingId, binding)
      if (other) return setNotice({ id: recordingId, kind: "conflict", binding, other })
      setBinding(user, recordingId, binding)
    }
    window.addEventListener("keydown", onKeyDown, true)
    return () => {
      window.removeEventListener("keydown", onKeyDown, true)
      setRecording(false)
    }
  }, [recordingId, setBinding, setRecording, user])

  const replace = (n: Extract<Notice, { kind: "conflict" }>) => {
    setBinding(user, n.other, UNBOUND)
    if (n.reset) reset(user, n.id)
    else setBinding(user, n.id, n.binding)
    setNotice(null)
  }

  const resetOne = (id: ShortcutId) => {
    const binding = DEFS[id].binding
    const other = binding === live.current[id] ? null : conflictFor(live.current, id, binding)
    if (other) return setNotice({ id, kind: "conflict", binding, other, reset: true })
    reset(user, id)
    setNotice(null)
  }

  return (
    <div className="flex flex-col gap-5">
      {shortcutGroups().map(({ group, ids }) => {
        const headingId = `shortcuts-${group.toLowerCase().replace(/\s+/g, "-")}`
        return (
          <section key={group} aria-labelledby={headingId} className="flex flex-col gap-2">
            <h4 id={headingId} className="text-xs font-medium text-muted-foreground">
              {group}
            </h4>
            <Card variant="settings">
              {ids.map((id) => {
                const mine = notice?.id === id ? notice : null
                const recording = recordingId === id
                return (
                  <div key={id} data-shortcut={id} className="flex flex-col gap-1 px-4 py-3">
                    <div className="flex items-center justify-between gap-5 text-sm">
                      <span>{DEFS[id].label}</span>
                      <div className="flex items-center gap-1.5">
                        {overrides && id in overrides && (
                          <Button
                            variant="ghost"
                            size="xs"
                            aria-label={`Reset ${DEFS[id].label} to its default`}
                            onClick={() => resetOne(id)}
                          >
                            Reset
                          </Button>
                        )}
                        <Button
                          variant="outline"
                          size="xs"
                          className="min-w-24"
                          aria-label={`Rebind ${DEFS[id].label}`}
                          onClick={() => {
                            setNotice(null)
                            setRecordingId(recording ? null : id)
                          }}
                        >
                          {recording ? (
                            "Press a key…"
                          ) : mine?.kind === "conflict" ? (
                            <span className="font-sans font-medium tabular-nums">
                              {formatBinding(mine.binding)}
                            </span>
                          ) : bindings[id] ? (
                            <span className="font-sans font-medium tabular-nums">
                              {formatBinding(bindings[id])}
                            </span>
                          ) : (
                            <span className="text-muted-foreground">Not set</span>
                          )}
                        </Button>
                      </div>
                    </div>
                    {recording && (
                      <p role="status" className="text-xs text-muted-foreground">
                        Esc cancels.
                      </p>
                    )}
                    {mine?.kind === "reserved" && (
                      <p role="alert" className="text-xs text-destructive">
                        Reserved by the browser
                      </p>
                    )}
                    {mine?.kind === "types" && (
                      <p role="alert" className="text-xs text-destructive">
                        Works in text fields, so it needs a modifier
                      </p>
                    )}
                    {mine?.kind === "conflict" && (
                      <div
                        role="alert"
                        ref={(el) => el?.scrollIntoView({ block: "nearest" })}
                        className="flex items-center gap-2 text-xs"
                      >
                        <span className="text-destructive">
                          {formatBinding(mine.binding)} is already used by {DEFS[mine.other].label}
                        </span>
                        <Button variant="outline" size="xs" onClick={() => replace(mine)}>
                          Replace
                        </Button>
                        <Button variant="ghost" size="xs" onClick={() => setNotice(null)}>
                          Cancel
                        </Button>
                      </div>
                    )}
                  </div>
                )
              })}
            </Card>
          </section>
        )
      })}
      <Button
        variant="outline"
        size="sm"
        className="w-fit"
        onClick={() => {
          resetAll(user)
          setNotice(null)
        }}
      >
        Reset all
      </Button>
    </div>
  )
}
