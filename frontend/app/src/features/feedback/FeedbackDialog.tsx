/** The Send feedback dialog, reached from the rail when the server names a feedback sink. */
import {
  useRef,
  useState,
  type ClipboardEvent,
  type CSSProperties,
  type DragEvent,
  type FormEvent,
} from "react"
import { createPortal } from "react-dom"
import { Crop, ImagePlus, ImageDown, Loader2, Plus, X } from "lucide-react"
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
import { Field, FieldLabel } from "@/components/ui/field"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@/components/ui/input-group"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { sessionViewQuery, useSendFeedback, toast } from "@/lib/api/queries"
import type { AgentSessionView, FeedbackReport } from "@/lib/api/types"
import { snapshotEvidence } from "@/lib/evidence"
import { useAuth } from "@/lib/stores/auth"
import { DialogBody } from "@/components/DialogBody"
import type { DialogProps } from "@/lib/stores/dialogs"
import { useProjectId } from "@/workspace"
import { useProjectSessions } from "@/features/assistant"
import {
  decodedBytes,
  ImageRefused,
  MAX_IMAGES,
  MAX_TOTAL_IMAGE_BYTES,
  prepareImage,
  type FeedbackImage,
} from "./images"
import { collectEnvironment } from "./environment"
import { buildReport } from "./report"
import { markDraftSent } from "./sent-drafts"
import { buildSnapshot } from "./snapshot"
import { WhatsSent } from "./WhatsSent"
import { CAPTURE_EXCLUDE, capturePage, type CaptureRect } from "./capture"
import { RegionSelector } from "./RegionSelector"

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

export function FeedbackDialog({ request, onOpenChange }: DialogProps<"feedback">) {
  const draft = request.prefill
  const { pathname: route } = useLocation()
  const { version, feedbackTranscript: local, user } = useAuth()
  const prefill = user?.email ?? ""
  const activeProjectId = useProjectId()
  const sessionId = useProjectSessions(activeProjectId).activeId ?? undefined
  const [kind, setKind] = useState<ReportKind>(draft?.kind ?? "bug")
  const [comment, setComment] = useState(draft?.comment ?? "")
  // Null until the user edits or clears it, so a late-arriving user still prefills it.
  const [contactEdit, setContactEdit] = useState<string | null>(null)
  const contact = contactEdit ?? prefill
  const [images, setImages] = useState<FeedbackImage[]>([])
  // Slots taken, including images still decoding, so a burst of files cannot pass the cap.
  const slots = useRef(0)
  // Decoded bytes of the attached images, kept in step with `images` for the total cap.
  const totalBytes = useRef(0)
  // Version and mode go along even with diagnostics off, the report is unreadable without them.
  const [diagnostics, setDiagnostics] = useState(true)
  const [screen, setScreen] = useState<"form" | "review">("form")
  const dialogRef = useRef<HTMLDivElement>(null)
  const [formHeight, setFormHeight] = useState<number | null>(null)
  // The report the "What's sent" view shows, frozen when it opens so Send posts exactly that.
  const [frozen, setFrozen] = useState<FeedbackReport | null>(null)
  const [error, setError] = useState<string | null>(null)
  // The dialog stays mounted but closed while the page is picked and rendered, so the form survives.
  const [phase, setPhase] = useState<"form" | "selecting" | "capturing">("form")
  // Depth of nested dragenter/dragleave pairs for a file drag over the dialog.
  const [dragDepth, setDragDepth] = useState(0)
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
  const [sessionView, setSessionView] = useState<AgentSessionView>()
  if (
    sessionView === undefined &&
    transcript.isFetchedAfterMount &&
    transcript.data !== undefined
  ) {
    setSessionView(transcript.data)
  }
  // Images arriving while a send is in flight would show but never be posted.
  const sending = send.isPending

  const appVersion = version?.version ?? "unknown"
  // Opening the view before the transcript lands would freeze a report without it.
  const transcriptLoading = local && !!sessionId && transcript.isFetching
  const atLimit = images.length >= MAX_IMAGES
  const valid = comment.trim().length > 0 && preparing === 0

  const reset = () => {
    setKind(draft?.kind ?? "bug")
    setComment(draft?.comment ?? "")
    setContactEdit(null)
    setImages([])
    slots.current = 0
    totalBytes.current = 0
    setDiagnostics(true)
    setScreen("form")
    setFrozen(null)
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
          // Logged rather than rethrown so the other files still go through.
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
    if (sending || screen === "review") return
    const files = Array.from(e.clipboardData.files).filter((f) => f.type.startsWith("image/"))
    if (files.length === 0) return
    e.preventDefault()
    void addFiles(files)
  }

  const takesDrop = !sending && screen === "form"
  const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer.types ?? []).includes("Files")

  const onDragEnter = (e: DragEvent) => {
    if (!takesDrop || !hasFiles(e)) return
    setDragDepth((n) => n + 1)
  }

  const onDragLeave = (e: DragEvent) => {
    if (!takesDrop || !hasFiles(e)) return
    setDragDepth((n) => Math.max(0, n - 1))
  }

  const onDrop = (e: DragEvent) => {
    e.preventDefault()
    setDragDepth(0)
    if (!takesDrop) return
    void addFiles(Array.from(e.dataTransfer.files))
  }

  const onRegion = async (rect: CaptureRect | null) => {
    if (!rect) {
      setPhase("form")
      return
    }
    setPhase("capturing")
    try {
      // Two frames let the dialog and the overlay leave the page before it is drawn.
      await new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())))
      const file = await capturePage(rect)
      setPhase("form")
      await addFiles([file])
    } catch (e) {
      console.error(e)
      toast.error("The capture failed.")
      setPhase("form")
    }
  }

  const currentReport = () => {
    const evidence = snapshotEvidence()
    return buildReport({
      kind,
      comment,
      contact,
      diagnostics,
      route,
      userAgent: navigator.userAgent,
      sessionId,
      evidence,
      environment: collectEnvironment(evidence.recent_routes),
      snapshot: local && diagnostics && sessionView ? buildSnapshot(sessionView) : null,
      images,
      draft: draft && { origin: draft.origin, assistant: draft.assistant },
    })
  }

  const post = (report: FeedbackReport) => {
    setError(null)
    send.mutate(report, {
      onSuccess: () => {
        if (draft) markDraftSent(draft.draftId)
        toast.success("Feedback sent")
        onOpenChange(false)
        reset()
      },
      onError: (err) => setError(err.message),
    })
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid || !version) return
    post(currentReport())
  }

  const showSent = () => {
    // What's sent scrolls inside the size the form had, instead of resizing the dialog.
    setFormHeight(dialogRef.current?.offsetHeight ?? null)
    setFrozen(currentReport())
    setError(null)
    setScreen("review")
  }

  return (
    <>
      <Dialog
        open={phase === "form"}
        onOpenChange={(next) => {
          onOpenChange(next)
          if (!next) reset()
        }}
      >
        <DialogContent
          size="md"
          ref={dialogRef}
          className={screen === "review" && formHeight ? "h-(--form-height)" : undefined}
          style={
            screen === "review" && formHeight
              ? ({ "--form-height": `${formHeight}px` } as CSSProperties)
              : undefined
          }
          {...{ [CAPTURE_EXCLUDE]: "" }}
          onPaste={onPaste}
          onDragOver={(e) => e.preventDefault()}
          onDragEnter={onDragEnter}
          onDragLeave={onDragLeave}
          onDrop={onDrop}
        >
          {dragDepth > 0 && takesDrop && (
            <div className="pointer-events-none absolute inset-2 z-raised flex flex-col items-center justify-center gap-2 rounded-sm border-2 border-dashed bg-popover text-sm font-medium text-muted-foreground">
              <ImageDown className="size-6" />
              Drop to attach
            </div>
          )}
          {screen === "review" && frozen ? (
            <WhatsSent
              report={frozen}
              images={images}
              diagnostics={diagnostics}
              version={appVersion}
              mode={mode}
              sending={sending}
              error={error}
              onBack={() => {
                setScreen("form")
                setFrozen(null)
                setError(null)
              }}
              onSend={() => post(frozen)}
            />
          ) : (
            <>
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
                    <div className="flex items-center justify-between gap-2">
                      <FieldLabel htmlFor="feedback-file">
                        Screenshots{" "}
                        <span className="font-normal text-muted-foreground">
                          {images.length === 0 ? "(optional)" : `${images.length} of ${MAX_IMAGES}`}
                        </span>
                      </FieldLabel>
                      <Button
                        type="button"
                        variant="muted"
                        size="sm"
                        className="relative -my-1 after:absolute after:inset-0 max-md:after:-inset-y-2 pointer-coarse:after:-inset-y-2"
                        disabled={sending || atLimit}
                        onClick={() => document.getElementById("feedback-file")?.click()}
                      >
                        <ImagePlus data-icon="inline-start" />
                        Upload
                      </Button>
                    </div>
                    {images.length === 0 ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="lg"
                        className="w-full"
                        disabled={sending || atLimit}
                        onClick={() => setPhase("selecting")}
                      >
                        <Crop className="text-muted-foreground" data-icon="inline-start" />
                        Capture part of the page
                      </Button>
                    ) : (
                      <ul className="flex flex-wrap gap-3">
                        {images.map((image, i) => (
                          <li key={`${image.name}-${i}`} className="relative">
                            <img
                              src={image.preview}
                              alt={image.name}
                              className="size-16 rounded-sm border object-cover"
                            />
                            <button
                              type="button"
                              aria-label={`Remove ${image.name}`}
                              className="absolute -top-1.5 -right-1.5 flex size-6 items-center justify-center rounded-full bg-popover text-foreground ring-1 ring-border transition-colors after:absolute after:-inset-2.5 hover:bg-muted disabled:pointer-events-none disabled:opacity-50"
                              disabled={sending}
                              onClick={() => removeImage(i)}
                            >
                              <X className="size-3" />
                            </button>
                          </li>
                        ))}
                        {!atLimit && (
                          <li>
                            <button
                              type="button"
                              aria-label="Capture part of the page"
                              disabled={sending}
                              onClick={() => setPhase("selecting")}
                              className="flex size-16 flex-col items-center justify-center gap-0.5 rounded-sm border border-dashed text-xs text-muted-foreground transition-colors hover:bg-muted disabled:pointer-events-none disabled:opacity-50"
                            >
                              <Plus className="size-4" />
                              Capture
                            </button>
                          </li>
                        )}
                      </ul>
                    )}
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
                  </Field>
                  <Field>
                    <FieldLabel htmlFor="feedback-contact">
                      Contact <span className="font-normal text-muted-foreground">(optional)</span>
                    </FieldLabel>
                    <InputGroup>
                      <InputGroupInput
                        id="feedback-contact"
                        maxLength={CONTACT_MAX}
                        placeholder="you@example.org"
                        value={contact}
                        onChange={(e) => setContactEdit(e.target.value)}
                      />
                      {contact && (
                        <InputGroupAddon align="inline-end">
                          <InputGroupButton
                            size="icon-xs"
                            aria-label="Clear contact"
                            className="relative after:absolute after:-inset-2.5"
                            onClick={() => setContactEdit("")}
                          >
                            <X />
                          </InputGroupButton>
                        </InputGroupAddon>
                      )}
                    </InputGroup>
                  </Field>
                  <div className="flex items-center justify-between gap-4">
                    <label className="flex items-center gap-2 text-sm">
                      <Switch checked={diagnostics} onCheckedChange={setDiagnostics} />
                      Include diagnostics
                    </label>
                    <Button
                      type="button"
                      variant="muted"
                      size="sm"
                      className="relative -my-1 after:absolute after:inset-0 max-md:after:-inset-y-2 pointer-coarse:after:-inset-y-2"
                      disabled={transcriptLoading || !valid || !version}
                      onClick={showSent}
                    >
                      See what's sent
                    </Button>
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
            </>
          )}
        </DialogContent>
      </Dialog>
      {phase === "selecting" && <RegionSelector onDone={(rect) => void onRegion(rect)} />}
      {phase === "capturing" && <CaptureShield />}
    </>
  )
}

/** Holds the page still while it is drawn: a click that opens another dialog would drop this one. */
function CaptureShield() {
  return createPortal(
    <div
      {...{ [CAPTURE_EXCLUDE]: "" }}
      data-testid="capture-shield"
      className="fixed inset-0 z-capture flex cursor-wait items-center justify-center"
    >
      <Loader2
        role="status"
        aria-label="Capturing"
        className="size-6 animate-spin text-muted-foreground"
      />
    </div>,
    document.body,
  )
}
