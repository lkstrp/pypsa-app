/**
 * The "Send feedback" dialog, reached from the sidebar footer when the server
 * names a feedback sink. Assembles its own context (route, browser, the active
 * chat session), takes up to three screenshots, and posts to /api/v1/feedback,
 * which relays to the console. Nothing leaves before Send.
 */
import {
  Fragment,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type FormEvent,
} from "react"
import { ChevronDown, ImagePlus, Loader2, X } from "lucide-react"
import { useQuery } from "@tanstack/react-query"
import { useLocation } from "react-router"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { sessionViewQuery, useSendFeedback, toast } from "@/lib/api/queries"
import type { AgentSessionView, FeedbackReport } from "@/lib/api/types"
import { snapshotEvidence } from "@/lib/evidence"
import { useAuth } from "@/stores/auth"
import { DialogBody } from "@/components/DialogBody"
import type { DialogProps } from "@/stores/dialogs"
import { useProjectId } from "@/workspace"
import { useProjectSessions } from "@/features/assistant"
import {
  decodedBytes,
  ImageRefused,
  MAX_IMAGES,
  MAX_TOTAL_IMAGE_BYTES,
  prepareImage,
  screenshotShortcut,
  type FeedbackImage,
} from "./images"
import { buildSnapshot } from "./snapshot"

type ReportKind = FeedbackReport["kind"]

const COMMENT_MAX = 4000
const CONTACT_MAX = 128

const KIND_LABEL: Record<ReportKind, string> = {
  bug: "Bug",
  idea: "Idea",
  other: "Other",
}
const KIND_PROMPT: Record<ReportKind, string> = {
  bug: "What happened?",
  idea: "What would help?",
  other: "What is on your mind?",
}
const KINDS: ReportKind[] = ["bug", "idea", "other"]

function isReportKind(value: string): value is ReportKind {
  return (KINDS as readonly string[]).includes(value)
}

/**
 * First matching browser family, checked in an order that resolves the
 * overlap (Edge and Chrome user agents both carry `Safari`, Chrome's also
 * carries `Chrome`), or the raw string cut to 40 chars when nothing matches.
 */
function browserName(userAgent: string): string {
  const families: [RegExp, string][] = [
    [/Edg\//, "Edge"],
    [/Firefox\//, "Firefox"],
    [/Chrome\//, "Chrome"],
    [/Safari\//, "Safari"],
  ]
  for (const [pattern, name] of families) {
    if (pattern.test(userAgent)) return name
  }
  return userAgent.slice(0, 40)
}

export function FeedbackDialog({ onOpenChange }: DialogProps<"feedback">) {
  const { pathname: route } = useLocation()
  const { version, feedbackTranscript: local } = useAuth()
  const activeProjectId = useProjectId()
  const sessionId = useProjectSessions(activeProjectId).activeId ?? undefined
  const [kind, setKind] = useState<ReportKind>("bug")
  const [comment, setComment] = useState("")
  const [contact, setContact] = useState("")
  const [images, setImages] = useState<FeedbackImage[]>([])
  // Slots taken, including images still decoding, so a burst of files cannot pass the cap.
  const slots = useRef(0)
  // Decoded bytes of the attached images, kept in step with `images` for the total cap.
  const totalBytes = useRef(0)
  // Version and mode go along even with diagnostics off, the report is unreadable without them.
  const [diagnostics, setDiagnostics] = useState(true)
  const [preview, setPreview] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Images still decoding: sending now would drop them.
  const [preparing, setPreparing] = useState(0)
  const send = useSendFeedback()
  const mode = version?.mode ?? "unknown"
  // Optional, so a failed read sends the report without a transcript instead of replacing the form.
  const transcript = useQuery({
    ...sessionViewQuery(sessionId),
    enabled: local && !!sessionId,
    throwOnError: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  // Frozen at the first read, so the panel's stream writing the shared cache cannot change the report.
  const [view, setView] = useState<AgentSessionView>()
  if (view === undefined && transcript.isFetchedAfterMount && transcript.data !== undefined) {
    setView(transcript.data)
  }
  // Images arriving while a send is in flight would show but never be posted.
  const sending = send.isPending

  const appVersion = version?.version ?? "unknown"
  const valid = comment.trim().length > 0 && preparing === 0

  const reset = () => {
    setKind("bug")
    setComment("")
    setContact("")
    setImages([])
    slots.current = 0
    totalBytes.current = 0
    setDiagnostics(true)
    setPreview(false)
    setError(null)
  }

  const addFiles = async (files: File[]) => {
    if (sending) return
    setPreparing((n) => n + 1)
    try {
      await addEach(files)
    } finally {
      setPreparing((n) => n - 1)
    }
  }

  const addEach = async (files: File[]) => {
    for (const file of files) {
      if (slots.current >= MAX_IMAGES) {
        toast.error(`Attach at most ${MAX_IMAGES} images. Remove one to add another.`)
        return
      }
      slots.current += 1
      try {
        const image = await prepareImage(file)
        const bytes = decodedBytes(image.data)
        if (totalBytes.current + bytes > MAX_TOTAL_IMAGE_BYTES) {
          slots.current -= 1
          toast.error(`${file.name} would take the images over 5 MB in total.`)
          continue
        }
        totalBytes.current += bytes
        setImages((prev) => [...prev, image])
      } catch (e) {
        slots.current -= 1
        if (e instanceof ImageRefused) {
          toast.error(e.message)
        } else {
          // Logged rather than rethrown so the other files still go through; the
          // console hook puts it in the evidence ring.
          console.error(e)
          toast.error(`${file.name} could not be added.`)
        }
      }
    }
  }

  const removeImage = (index: number) => {
    if (sending) return
    slots.current -= 1
    totalBytes.current -= decodedBytes(images[index].data)
    setImages((prev) => prev.filter((_, i) => i !== index))
  }

  const onPaste = (e: ClipboardEvent) => {
    if (sending) return
    const files = Array.from(e.clipboardData.files).filter((f) => f.type.startsWith("image/"))
    if (files.length === 0) return
    e.preventDefault()
    void addFiles(files)
  }

  const onDrop = (e: DragEvent) => {
    e.preventDefault()
    if (sending) return
    void addFiles(Array.from(e.dataTransfer.files))
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid || !version) return
    setError(null)
    const evidence = diagnostics ? snapshotEvidence() : { client_errors: [], api_failures: [] }
    const report: FeedbackReport = {
      kind,
      comment: comment.trim(),
      ...(contact.trim() ? { contact: contact.trim() } : {}),
      context: diagnostics
        ? {
            route,
            user_agent: navigator.userAgent,
            ...(sessionId ? { session_id: sessionId } : {}),
          }
        : { route: "", user_agent: "" },
      diagnostics: {
        ...evidence,
        snapshot: local && diagnostics && view ? buildSnapshot(view) : null,
      },
      images: images.map(({ name, media_type, data }) => ({
        name,
        media_type,
        data,
      })),
    }
    send.mutate(report, {
      onSuccess: () => {
        toast.success("Feedback sent")
        onOpenChange(false)
        reset()
      },
      onError: (err) => setError(err.message),
    })
  }

  const trimmedComment = comment.trim()
  const trimmedContact = contact.trim()
  const previewRows: [string, string, boolean?][] = [
    ["Version", appVersion, true],
    ["Mode", mode],
    [
      "Comment",
      trimmedComment.length > 60 ? `${trimmedComment.slice(0, 60)}…` : trimmedComment || "–",
    ],
    ["Contact", trimmedContact || "–"],
    ["Images", images.length ? images.map((i) => i.name).join(", ") : "none"],
    ...(diagnostics
      ? ([
          ["Route", route, true],
          ["Browser", browserName(navigator.userAgent)],
          ...(sessionId ? [["Chat", sessionId.slice(0, 8), true]] : []),
          ["Client errors", String(snapshotEvidence().client_errors.length)],
          ["Failed API calls", String(snapshotEvidence().api_failures.length)],
          ...(local && view ? [["Transcript", "Chat transcript"]] : []),
        ] as [string, string, boolean?][])
      : []),
  ]

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        onOpenChange(next)
        if (!next) reset()
      }}
    >
      <DialogContent size="md" onPaste={onPaste}>
        <DialogHeader>
          <DialogTitle>Send feedback</DialogTitle>
        </DialogHeader>
        <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col gap-4">
          <DialogBody>
            <Field>
              <FieldLabel>Type</FieldLabel>
              <ToggleGroup
                aria-label="Type"
                variant="segmented"
                value={[kind]}
                onValueChange={(v) => {
                  const next = v[0]
                  if (next && isReportKind(next)) setKind(next)
                }}
              >
                {KINDS.map((k) => (
                  <ToggleGroupItem key={k} value={k}>
                    {KIND_LABEL[k]}
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
            </Field>
            <Field>
              <FieldLabel htmlFor="feedback-comment">{KIND_PROMPT[kind]}</FieldLabel>
              <Textarea
                id="feedback-comment"
                autoFocus
                required
                rows={4}
                maxLength={COMMENT_MAX}
                value={comment}
                onChange={(e) => setComment(e.target.value)}
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="feedback-file">
                Screenshots <span className="font-normal text-muted-foreground">(optional)</span>
              </FieldLabel>
              <div
                data-testid="feedback-images"
                aria-disabled={sending}
                className="flex flex-wrap items-center gap-3 rounded-lg border border-dashed p-2 transition-opacity aria-disabled:opacity-50"
                onDragOver={(e) => e.preventDefault()}
                onDrop={onDrop}
              >
                {images.length > 0 && (
                  <ul className="flex flex-wrap gap-3">
                    {images.map((image, i) => (
                      <li key={`${image.name}-${i}`} className="relative">
                        <img
                          src={image.preview}
                          alt={image.name}
                          className="size-16 rounded-sm border object-cover"
                        />
                        <Button
                          type="button"
                          variant="outline"
                          size="icon-xs"
                          aria-label={`Remove ${image.name}`}
                          className="absolute -top-1.5 -right-1.5"
                          disabled={sending}
                          onClick={() => removeImage(i)}
                        >
                          <X />
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
                <Button
                  type="button"
                  variant="muted"
                  size="xs"
                  disabled={sending}
                  onClick={() => document.getElementById("feedback-file")?.click()}
                >
                  <ImagePlus data-icon="inline-start" />
                  Browse
                </Button>
                <span className="min-w-0 flex-1 text-sm text-muted-foreground">
                  Drop or paste images here
                </span>
                <input
                  id="feedback-file"
                  type="file"
                  accept="image/*"
                  multiple
                  hidden
                  disabled={sending}
                  onChange={(e) => {
                    void addFiles(Array.from(e.target.files ?? []))
                    e.target.value = ""
                  }}
                />
              </div>
              <FieldDescription className="text-pretty">
                {screenshotShortcut()} takes a screenshot. Up to {MAX_IMAGES} images.
              </FieldDescription>
            </Field>
            <Field>
              <FieldLabel htmlFor="feedback-contact">
                Contact <span className="font-normal text-muted-foreground">(optional)</span>
              </FieldLabel>
              <Input
                id="feedback-contact"
                maxLength={CONTACT_MAX}
                placeholder="you@example.org"
                value={contact}
                onChange={(e) => setContact(e.target.value)}
              />
              <FieldDescription>Email or handle, if you want a reply.</FieldDescription>
            </Field>
            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between gap-4">
                <label className="flex items-center gap-2 text-sm">
                  <Switch checked={diagnostics} onCheckedChange={setDiagnostics} />
                  Include diagnostics
                </label>
                <Button
                  type="button"
                  variant="muted"
                  size="xs"
                  aria-expanded={preview}
                  onClick={() => setPreview(!preview)}
                >
                  {preview ? "Hide" : "Preview"}
                  <ChevronDown
                    data-icon="inline-end"
                    className={preview ? "rotate-180" : undefined}
                  />
                </Button>
              </div>
              {preview && (
                <dl className="grid grid-cols-fields gap-x-6 gap-y-1.5 rounded-md bg-muted px-3 py-2 text-sm wrap-anywhere">
                  {previewRows.map(([label, value, mono]) => (
                    <Fragment key={label}>
                      <dt className="text-muted-foreground">{label}</dt>
                      <dd className={mono ? "font-mono text-xs break-all" : undefined}>{value}</dd>
                    </Fragment>
                  ))}
                </dl>
              )}
            </div>
            {error && (
              <Alert variant="destructive">
                <AlertDescription>{error}</AlertDescription>
              </Alert>
            )}
          </DialogBody>
          <DialogFooter>
            <DialogClose render={<Button variant="outline" className="min-w-24" />}>
              Cancel
            </DialogClose>
            <Button type="submit" className="min-w-24" disabled={!valid || sending}>
              {sending && <Loader2 className="size-4 animate-spin" />}
              Send feedback
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
