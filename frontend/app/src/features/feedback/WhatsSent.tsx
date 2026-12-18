/** The read-only "What's sent" view: the frozen report as the relay will receive it, swapped into the dialog. */
import { Fragment, type ReactNode } from "react"
import { ArrowLeft, Loader2 } from "lucide-react"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Card } from "@/components/ui/card"
import { Surface } from "@/components/ui/surface"
import type { FeedbackReport } from "@/lib/api/types"
import { DialogBody } from "@/components/DialogBody"
import { formatBytes, humanize } from "@/lib/format"
import { decodedBytes, MAX_IMAGES, type FeedbackImage } from "./images"
import { browserName } from "./report"

const KIND_LABEL: Record<FeedbackReport["kind"], string> = {
  bug: "Bug",
  idea: "Idea",
  other: "Other",
}

function Section({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-sm font-medium">
        {title}
        {note && <span className="ml-1.5 font-normal text-muted-foreground">{note}</span>}
      </h3>
      {children}
    </section>
  )
}

function Rows({ children }: { children: ReactNode }) {
  return (
    <dl className="grid grid-cols-fields-fixed gap-x-6 gap-y-1.5 text-sm wrap-anywhere">
      {children}
    </dl>
  )
}

function Row({ label, mono, children }: { label: string; mono?: boolean; children: ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className={mono ? "font-mono text-xs" : undefined}>{children}</dd>
    </>
  )
}

function List({ title, empty, children }: { title: string; empty: boolean; children: ReactNode }) {
  if (empty) {
    return (
      <Rows>
        <Row label={title}>None</Row>
      </Rows>
    )
  }
  return (
    <div className="flex flex-col gap-1">
      <h4 className="text-sm text-muted-foreground">{title}</h4>
      <Card variant="well">
        <ul className="max-h-40 overflow-y-auto px-3 py-2 font-mono text-xs">{children}</ul>
      </Card>
    </div>
  )
}

/** Version with break opportunities at the dots and before the local `+`. */
function breakable(version: string): ReactNode {
  return version.split(/(?=[.+])/).map((part, i) => (
    <Fragment key={i}>
      {i > 0 && <wbr />}
      {part}
    </Fragment>
  ))
}

interface WhatsSentProps {
  report: FeedbackReport
  images: FeedbackImage[]
  diagnostics: boolean
  version: string
  mode: string
  onBack: () => void
  onSend: () => void
  sending: boolean
  error?: string | null
}

export function WhatsSent({
  report,
  images,
  diagnostics,
  version,
  mode,
  onBack,
  onSend,
  sending,
  error,
}: WhatsSentProps) {
  const {
    client_errors = [],
    client_warnings = [],
    api_failures = [],
    environment,
    snapshot,
    assistant,
  } = report.diagnostics ?? {}
  const recentRoutes = environment?.recent_routes ?? []
  const chat = report.context.session_id
  return (
    <>
      <DialogHeader>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label="Back"
            disabled={sending}
            onClick={onBack}
          >
            <ArrowLeft />
          </Button>
          <DialogTitle>What's sent</DialogTitle>
        </div>
      </DialogHeader>
      <div className="flex min-h-0 flex-1 flex-col gap-4">
        <DialogBody>
          <Section title="Report">
            <Rows>
              <Row label="Type">{KIND_LABEL[report.kind]}</Row>
              <Row label="Comment">
                <span className="whitespace-pre-wrap">{report.comment}</span>
              </Row>
              <Row label="Contact">{report.contact ?? "–"}</Row>
              {report.origin === "assistant" && <Row label="Origin">Assistant</Row>}
              {assistant && (
                <>
                  <Row label="Turn" mono>
                    {assistant.message_id}
                  </Row>
                  <Row label="Tool calls">
                    {assistant.tool_calls.length === 0 ? (
                      "None"
                    ) : (
                      <ul className="flex flex-col gap-1">
                        {assistant.tool_calls.map((call, i) => (
                          <li key={i}>
                            <span className="font-mono text-xs">{call.name}</span>
                            <p className="font-mono text-xs break-all whitespace-pre-wrap">
                              {call.args}
                            </p>
                            {call.error && (
                              <p className="text-xs text-muted-foreground">{call.error}</p>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </Row>
                </>
              )}
            </Rows>
          </Section>
          <Section
            title="Screenshots"
            note={images.length === 0 ? undefined : `${images.length} of ${MAX_IMAGES}`}
          >
            {images.length === 0 ? (
              <p className="text-sm text-muted-foreground">None</p>
            ) : (
              <>
                <ul className="flex flex-col gap-2">
                  {images.map((image, i) => (
                    <li key={`${image.name}-${i}`} className="flex items-center gap-3 text-sm">
                      <Surface
                        variant="thumb"
                        render={<img src={image.preview} alt="" />}
                        className="size-12"
                      />
                      <span className="min-w-0 flex-1 truncate">{image.name}</span>
                      <span className="text-muted-foreground">
                        {formatBytes(decodedBytes(image.data))}
                      </span>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </Section>
          <Section title="Diagnostics">
            <Rows>
              <Row label="Version" mono>
                {breakable(version)}
              </Row>
              <Row label="Mode">{mode}</Row>
              {diagnostics && (
                <>
                  <Row label="Route" mono>
                    {report.context.route.split("/").map((part, i) => (
                      <Fragment key={i}>
                        {i > 0 && <wbr />}
                        {i > 0 && "/"}
                        {part}
                      </Fragment>
                    ))}
                  </Row>
                  <Row label="Browser">{browserName(report.context.user_agent)}</Row>
                  {chat && (
                    <Row label="Chat" mono>
                      {chat.slice(0, 8)}
                    </Row>
                  )}
                  {snapshot && <Row label="Transcript">Chat transcript</Row>}
                </>
              )}
            </Rows>
            {diagnostics ? (
              <>
                <List title="Client errors" empty={client_errors.length === 0}>
                  {client_errors.map((e, i) => (
                    <li key={i} className="flex flex-wrap gap-x-2 py-0.5 break-all">
                      <span className="text-muted-foreground">{e.at}</span>
                      <span>{e.kind}</span>
                      <span>{e.message}</span>
                    </li>
                  ))}
                </List>
                <List title="Warnings" empty={client_warnings.length === 0}>
                  {client_warnings.map((w, i) => (
                    <li key={i} className="flex flex-wrap gap-x-2 py-0.5 break-all">
                      <span className="text-muted-foreground">{w.at}</span>
                      <span>{w.kind}</span>
                      <span>{w.message}</span>
                    </li>
                  ))}
                </List>
                <List title="Failed API calls" empty={api_failures.length === 0}>
                  {api_failures.map((f, i) => (
                    <li key={i} className="flex flex-wrap gap-x-2 py-0.5 break-all">
                      <span className="text-muted-foreground">{f.at}</span>
                      <span>{f.method}</span>
                      <span>{f.status}</span>
                      <span>{f.path}</span>
                      {f.request_id && (
                        <span className="text-muted-foreground">{f.request_id}</span>
                      )}
                    </li>
                  ))}
                </List>
              </>
            ) : (
              <p className="text-sm text-muted-foreground">
                Only the app version and mode are sent.
              </p>
            )}
          </Section>
          {diagnostics && environment && (
            <Section title="Environment">
              <Rows>
                <Row label="Window">
                  {environment.viewport.width} × {environment.viewport.height} at{" "}
                  {environment.viewport.device_pixel_ratio}x
                </Row>
                <Row label="WebGL">
                  {environment.webgl.webgl2 ? "WebGL2" : "No WebGL2"}
                  {" · "}
                  {environment.webgl.renderer ?? "Hidden by the browser"}
                </Row>
                <Row label="Theme">{humanize(environment.theme)}</Row>
                <Row label="Project" mono={environment.project_id != null}>
                  {environment.project_id ?? "–"}
                </Row>
                <Row label="Network" mono={environment.network_id != null}>
                  {environment.network_id ?? "–"}
                </Row>
                <Row label="Map">
                  {!environment.map
                    ? "No map open"
                    : environment.map.center && environment.map.zoom != null
                      ? `${environment.map.center[0]}, ${environment.map.center[1]} at zoom ${environment.map.zoom}`
                      : "Camera not set"}
                </Row>
              </Rows>
              {environment.map && (
                <List title="Map layers" empty={environment.map.layers.length === 0}>
                  {environment.map.layers.map((l) => (
                    <li key={l.id} className="py-0.5 break-all">
                      {l.id} {l.type} {l.visible ? "visible" : "hidden"}
                    </li>
                  ))}
                </List>
              )}
              <List title="Recent routes" empty={recentRoutes.length === 0}>
                {recentRoutes.map((r, i) => (
                  <li key={i} className="py-0.5 break-all">
                    {r}
                  </li>
                ))}
              </List>
            </Section>
          )}
          {error && (
            <Alert variant="destructive">
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" variant="outline" disabled={sending} onClick={onBack}>
            Back to the report
          </Button>
          <Button type="button" className="min-w-24" disabled={sending} onClick={onSend}>
            {sending && <Loader2 className="size-4 animate-spin" />}
            Send feedback
          </Button>
        </DialogFooter>
      </div>
    </>
  )
}
