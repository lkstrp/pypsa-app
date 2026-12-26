/**
 * One feedback report: its facts, comment, diagnostics and images, the actions
 * on it, and the local transcript snapshot when its session has no spans.
 */
import { Eye, EyeOff, MessageSquare, Trash2 } from "lucide-react"
import { useState, type ReactNode } from "react"
import { Link, useNavigate } from "react-router"
import { Header } from "@/components/shell/Header"
import { PageHeader } from "@/components/shell/PageHeader"
import { ErrorState, LoadingState, NotFound } from "@/components/states"
import { useSegmentParam } from "@/lib/segment"
import { cn } from "@/lib/utils"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { buttonVariants } from "@/components/ui/button-variants"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import type { FeedbackDetail } from "@/lib/api/client"
import { useDeleteReport, useReport, useSetSeen, type AgentMessage } from "@/lib/api/queries"
import { MessageList } from "@/features/session"
import { errorText, formatTimestamp } from "@/lib/format"

const STATUSES = ["complete", "queued", "streaming", "error", "cancelled", "interrupted"]

const isStr = (v: unknown): v is string => typeof v === "string"
const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null
const allStr = (v: unknown): boolean => Array.isArray(v) && v.every(isStr)
const optStr = (v: unknown): boolean => v == null || isStr(v)

/** True when `part` holds what MessageList reads for its type. */
function validPart(part: unknown): boolean {
  if (!isRecord(part)) return false
  switch (part.type) {
    case "text":
      return part.text === undefined || isStr(part.text)
    case "tool-call":
    case "run-ref":
    case "document-ref":
      return isStr(part.name)
    case "change-card":
      return Array.isArray(part.files) && optStr(part.from_tree) && optStr(part.to_tree)
    case "chart":
    case "chart-ref":
    case "table":
      return isStr(part.title)
    case "ask":
      return Array.isArray(part.questions)
    case "answer":
      return isStr(part.key) && allStr(part.values)
    default:
      return true
  }
}

/** The snapshot's `messages` if a valid non-empty list, else null, since the snapshot is untrusted JSON. */
function messagesOf(snapshot: Record<string, unknown>): AgentMessage[] | null {
  const messages = snapshot.messages
  if (!Array.isArray(messages) || messages.length === 0) return null
  const ok = messages.every(
    (m) =>
      isRecord(m) &&
      isStr(m.id) &&
      isStr(m.role) &&
      isStr(m.status) &&
      STATUSES.includes(m.status) &&
      Array.isArray(m.parts) &&
      m.parts.every(validPart),
  )
  return ok ? (messages as AgentMessage[]) : null
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="flex flex-col gap-1">
      <h2 className="text-sm font-medium">{title}</h2>
      {children}
    </section>
  )
}

function Snapshot({ snapshot }: { snapshot: Record<string, unknown> }) {
  const messages = messagesOf(snapshot)
  return (
    <Section title="Snapshot">
      {messages ? (
        <div className="flex flex-col gap-3 rounded-md border border-border p-3">
          <MessageList messages={messages} />
        </div>
      ) : (
        <pre className="overflow-auto rounded-md border border-border p-3 text-xs">
          {JSON.stringify(snapshot, null, 2)}
        </pre>
      )}
    </Section>
  )
}

const TH = "px-3 py-1.5 text-left font-medium whitespace-nowrap first:pl-0"
const TD = "px-3 py-1.5 first:pl-0"

type Diagnostics = FeedbackDetail["diagnostics"]

function Pairs({ rows }: { rows: [string, unknown][] }) {
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
      {rows.map(([key, value]) => (
        <div key={key} className="contents">
          <dt className="text-muted-foreground">{key}</dt>
          <dd className="font-mono text-xs break-all">{value == null ? "–" : String(value)}</dd>
        </div>
      ))}
    </dl>
  )
}

function Environment({ env }: { env: NonNullable<Diagnostics["environment"]> }) {
  const { viewport: v, webgl, map } = env
  const layers = map?.layers ?? []
  return (
    <Section title="Environment">
      <Pairs
        rows={[
          ["viewport", `${v.width}×${v.height} @${v.device_pixel_ratio}x`],
          ["webgl", `${webgl.webgl2 ? "webgl2" : "webgl1"}, ${webgl.renderer ?? "renderer unknown"}`],
          ["theme", env.theme],
          ["project_id", env.project_id],
          ["network_id", env.network_id],
          ["map", map && (map.center && map.zoom != null ? `center ${map.center.join(", ")}, zoom ${map.zoom}` : "camera not set")],
          ["layers", layers.length ? layers.map((l) => `${l.id} (${l.type})${l.visible ? "" : " hidden"}`).join(", ") : null],
          ["recent_routes", (env.recent_routes ?? []).join(" → ") || null],
        ]}
      />
    </Section>
  )
}

function ClientMessages({ title, entries }: { title: string; entries: NonNullable<Diagnostics["client_errors"]> }) {
  if (entries.length === 0) return null
  return (
    <Section title={title}>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-xs text-muted-foreground">
            <tr className="border-b border-border">
              <th className={TH}>At</th>
              <th className={TH}>Kind</th>
              <th className={TH}>Message</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e, i) => (
              <tr key={i} className="border-b border-border last:border-0">
                <td className={`${TD} whitespace-nowrap`}>{formatTimestamp(e.at)}</td>
                <td className={TD}>{e.kind}</td>
                <td className={`${TD} break-words`}>{e.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  )
}

// Context keys the facts list already shows.
const IN_FACTS = new Set(["service_name", "app_version", "user_hash"])

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="contents">
      <dt className="text-muted-foreground">{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}

function Facts({ report }: { report: FeedbackDetail }) {
  return (
    <dl aria-label="Facts" className="grid grid-cols-[max-content_1fr] items-center gap-x-4 gap-y-1.5 text-sm">
      <Fact label="Kind">
        <Badge variant="outline">{report.kind}</Badge>
      </Fact>
      {report.origin && (
        <Fact label="Origin">
          <Badge variant="outline">{report.origin}</Badge>
        </Fact>
      )}
      <Fact label="Source">
        <span className="font-mono text-xs">{report.service_name}</span>
      </Fact>
      <Fact label="Trust">
        <Badge variant={report.trusted ? "secondary" : "outline"}>{report.trusted ? "trusted" : "untrusted"}</Badge>
      </Fact>
      <Fact label="Received">{formatTimestamp(report.received_at)}</Fact>
      <Fact label="Reporter">{report.reporter ?? "–"}</Fact>
      <Fact label="Status">
        <Badge variant="outline">{report.status}</Badge>
      </Fact>
      <Fact label="Issue">{report.issue != null ? `#${report.issue}` : "–"}</Fact>
      <Fact label="Note">{report.note ?? "–"}</Fact>
      <Fact label="Version">
        <span className="font-mono text-xs">{report.context.app_version}</span>
      </Fact>
      <Fact label="User">
        <span className="font-mono text-xs">{report.context.user_hash ?? "–"}</span>
      </Fact>
    </dl>
  )
}

function Assistant({ assistant }: { assistant: NonNullable<Diagnostics["assistant"]> }) {
  const calls = assistant.tool_calls ?? []
  return (
    <Section title="Assistant">
      <p className="text-sm">
        Turn <span className="font-mono text-xs">{assistant.message_id}</span>
      </p>
      {calls.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-xs text-muted-foreground">
              <tr className="border-b border-border">
                <th className={TH}>Tool</th>
                <th className={TH}>Args</th>
                <th className={TH}>Error</th>
              </tr>
            </thead>
            <tbody>
              {calls.map((c, i) => (
                <tr key={i} className="border-b border-border align-top last:border-0">
                  <td className={`${TD} font-mono text-xs whitespace-nowrap`}>{c.name}</td>
                  <td className={`${TD} font-mono text-xs break-all whitespace-pre-wrap`}>{c.args}</td>
                  <td className={`${TD} font-mono text-xs break-all whitespace-pre-wrap`}>{c.error ?? "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  )
}

function ApiFailures({ failures }: { failures: NonNullable<Diagnostics["api_failures"]> }) {
  if (failures.length === 0) return null
  return (
    <Section title="API failures">
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-xs text-muted-foreground">
            <tr className="border-b border-border">
              <th className={TH}>At</th>
              <th className={TH}>Method</th>
              <th className={TH}>Path</th>
              <th className={TH}>Status</th>
              <th className={TH}>Request id</th>
            </tr>
          </thead>
          <tbody>
            {failures.map((f, i) => (
              <tr key={i} className="border-b border-border last:border-0">
                <td className={`${TD} whitespace-nowrap`}>{formatTimestamp(f.at)}</td>
                <td className={`${TD} whitespace-nowrap`}>{f.method}</td>
                <td className={`${TD} font-mono text-xs whitespace-nowrap`}>{f.path}</td>
                <td className={`${TD} whitespace-nowrap`}>{f.status}</td>
                <td className={`${TD} font-mono text-xs whitespace-nowrap`}>{f.request_id ?? "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  )
}

function ReportBody({ report }: { report: FeedbackDetail }) {
  const {
    client_errors: clientErrors = [],
    client_warnings: clientWarnings = [],
    api_failures: apiFailures = [],
    environment,
    snapshot,
    assistant,
  } = report.diagnostics
  const images = report.image_urls ?? []

  return (
    <div className="flex max-w-5xl flex-col gap-5">
      <Facts report={report} />
      <Section title="Comment">
        <p className="text-sm whitespace-pre-wrap">{report.comment}</p>
      </Section>
      <Section title="Contact">
        <p className="text-sm">{report.contact ?? <span className="text-muted-foreground">–</span>}</p>
      </Section>
      <ClientMessages title="Client errors" entries={clientErrors} />
      <ClientMessages title="Client warnings" entries={clientWarnings} />
      <ApiFailures failures={apiFailures} />
      {images.length > 0 && (
        <Section title="Images">
          <div className="flex flex-wrap gap-2">
            {images.map((url, i) => (
              <a key={url} href={url} target="_blank" rel="noreferrer" className="block rounded-md border border-border">
                <img src={url} alt={`Attachment ${i + 1}`} className="size-40 rounded-md object-contain" />
              </a>
            ))}
          </div>
        </Section>
      )}
      <Section title="Context">
        <Pairs rows={Object.entries(report.context).filter(([key]) => !IN_FACTS.has(key))} />
      </Section>
      {assistant && <Assistant assistant={assistant} />}
      {environment && <Environment env={environment} />}
      {!report.has_spans && snapshot && <Snapshot snapshot={snapshot} />}
    </div>
  )
}

function ReportActions({ report, setSeen }: { report: FeedbackDetail; setSeen: ReturnType<typeof useSetSeen> }) {
  const navigate = useNavigate()
  const remove = useDeleteReport()
  const [confirming, setConfirming] = useState(false)

  return (
    <>
      <Button variant="outline" size="sm" disabled={setSeen.isPending} onClick={() => setSeen.mutate(!report.seen)}>
        {report.seen ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
        {report.seen ? "Mark unseen" : "Mark seen"}
      </Button>
      {report.has_spans && report.session_id && (
        <Link
          to={`/sessions/${encodeURIComponent(report.session_id)}`}
          className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
        >
          <MessageSquare className="size-4" />
          Open session
        </Link>
      )}
      <Button variant="outline" size="sm" onClick={() => setConfirming(true)}>
        <Trash2 className="size-4" />
        Delete
      </Button>
      <Dialog
        open={confirming}
        onOpenChange={(open) => {
          // Closing mid-delete would reset the mutation and drop its navigate.
          if (!open && remove.isPending) return
          setConfirming(open)
          if (!open) remove.reset()
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete report?</DialogTitle>
            <DialogDescription>This removes the report and its images for good.</DialogDescription>
          </DialogHeader>
          {remove.error && (
            <p role="alert" className="text-sm text-destructive">
              {errorText(remove.error)}
            </p>
          )}
          <DialogFooter>
            <DialogClose render={<Button variant="outline" disabled={remove.isPending} />}>Cancel</DialogClose>
            <Button
              variant="destructive"
              disabled={remove.isPending}
              onClick={() => remove.mutate(report.id, { onSuccess: () => navigate("/inbox") })}
            >
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}

export function ReportPage() {
  const id = useSegmentParam("id")
  if (id === null) return <NotFound />
  return <Report id={id} />
}

function Report({ id }: { id: string }) {
  const { data: report, error, isError, refetch } = useReport(id)
  // Owned here so its error shows in the page body: the header row does not wrap.
  const setSeen = useSetSeen(id)

  return (
    <div className="flex h-full flex-col">
      <Header
        breadcrumb={
          <>
            <Link to="/inbox" className="text-muted-foreground hover:text-foreground">
              Inbox
            </Link>
            <span className="text-muted-foreground">/</span>
            <span className="mr-3 min-w-0 truncate font-mono text-xs">{id}</span>
          </>
        }
      />
      <PageHeader title="Report">{report && <ReportActions report={report} setSeen={setSeen} />}</PageHeader>
      <main className="min-h-0 flex-1 overflow-auto p-4">
        {setSeen.error && (
          <p role="alert" className="mb-3 text-sm text-destructive">
            {errorText(setSeen.error)}
          </p>
        )}
        {report ? (
          <ReportBody report={report} />
        ) : isError ? (
          <ErrorState error={error} refetch={refetch} />
        ) : (
          <LoadingState label="Loading report…" />
        )}
      </main>
    </div>
  )
}
