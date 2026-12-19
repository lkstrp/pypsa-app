import { ArrowUp, Mic, Plus } from "lucide-react"
import { useEffect, useImperativeHandle, useRef } from "react"
import type { FormEvent, KeyboardEvent, ReactNode, Ref } from "react"
import { Button } from "@/components/ui/button"
import { InputGroup, InputGroupAddon, InputGroupTextarea } from "@/components/ui/input-group"
import type { OutgoingMessage } from "@/lib/api/queries"
import { cn } from "@/lib/utils"

interface PromptInputProps {
  onSubmit: (message: Omit<OutgoingMessage, "context">) => void
  status: "ready" | "streaming"
  onStop: () => void
  value: string
  onChange: (v: string) => void
  disabled?: boolean
  placeholder?: string
  className?: string
  autoFocus?: boolean
  /** Lets Send fire on empty text, for a turn that carries no words of its own. */
  allowEmpty?: boolean
  /** A muted 12px line centred under the composer. */
  hint?: ReactNode
  /** The textarea, for a caller that moves focus into the composer. */
  inputRef?: Ref<HTMLTextAreaElement>
}

/**
 * Chat composer. Enter sends, Shift+Enter breaks the line, and send becomes stop while streaming.
 */
function PromptInput({
  onSubmit,
  status,
  onStop,
  value,
  onChange,
  disabled,
  placeholder = "Ask anything…",
  className,
  autoFocus,
  allowEmpty = false,
  hint,
  inputRef,
}: PromptInputProps) {
  const streaming = status === "streaming"
  const canSubmit = !disabled && !streaming && (value.trim().length > 0 || allowEmpty)

  const textareaRef = useRef<HTMLTextAreaElement>(null)
  useImperativeHandle(inputRef, () => textareaRef.current!, [])
  const wasDisabled = useRef(false)
  useEffect(() => {
    // The browser drops focus from a textarea that goes disabled (a send's
    // pending blip), so give it back when the blip ends, unless the user
    // parked focus elsewhere meanwhile.
    if (wasDisabled.current && !disabled && document.activeElement === document.body) {
      textareaRef.current?.focus()
    }
    wasDisabled.current = Boolean(disabled)
  }, [disabled])

  function submit(event: FormEvent) {
    event.preventDefault()
    if (!canSubmit) return
    onSubmit({ content: value.trim() })
  }

  // Native autoFocus only acts at mount; a kept-mounted pane gaining it later needs a nudge.
  useEffect(() => {
    if (autoFocus) textareaRef.current?.focus()
  }, [autoFocus])

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // IME candidate selection also fires Enter, so let composition finish first.
    if (event.nativeEvent.isComposing) return
    if (event.key !== "Enter" || event.shiftKey || event.defaultPrevented) return
    submit(event)
  }

  return (
    <div className={cn("relative", className)}>
      <form data-slot="ai-prompt-input" onSubmit={submit}>
        <InputGroup variant="composer">
          <InputGroupTextarea
            ref={textareaRef}
            value={value}
            rows={1}
            disabled={disabled}
            placeholder={placeholder}
            autoFocus={autoFocus}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={handleKeyDown}
            className="max-h-48 min-h-5 p-0 text-sm disabled:opacity-100 disabled:placeholder:opacity-70 md:text-sm"
          />
          <InputGroupAddon
            align="block-end"
            className="mt-3.5 gap-1 p-0 group-has-[textarea:disabled]/input-group:opacity-50"
          >
            {/* Visual stubs until file upload and dictation are wired up. */}
            <Button
              type="button"
              size="icon"
              variant="muted"
              shape="pill"
              className="size-6.5"
              aria-label="Attach"
            >
              <Plus />
            </Button>
            <div className="ml-auto flex items-center gap-1.5">
              <Button
                type="button"
                size="icon"
                variant="muted"
                shape="pill"
                className="size-7.5"
                aria-label="Dictate"
              >
                <Mic />
              </Button>
              {streaming ? (
                <Button
                  data-slot="ai-prompt-input-stop"
                  type="button"
                  size="icon"
                  variant="solid"
                  shape="pill"
                  className="size-7.5"
                  aria-label="Stop"
                  onClick={onStop}
                >
                  <svg viewBox="0 0 24 24" className="size-3.5" aria-hidden="true">
                    <rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" />
                  </svg>
                </Button>
              ) : (
                <span className="flex group-has-[textarea:disabled]/input-group:opacity-45">
                  <Button
                    data-slot="ai-prompt-input-submit"
                    type="submit"
                    size="icon"
                    variant="send"
                    shape="pill"
                    className="size-7.5"
                    aria-label="Send"
                    disabled={!canSubmit}
                  >
                    <ArrowUp />
                  </Button>
                </span>
              )}
            </div>
          </InputGroupAddon>
        </InputGroup>
      </form>
      {hint && <p className="mt-2 text-center text-xs text-muted-foreground">{hint}</p>}
    </div>
  )
}

export { PromptInput }
