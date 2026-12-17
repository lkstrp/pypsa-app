/** One feedback report, linking to its session when it has spans, else showing the snapshot inline. */
import { Trash2 } from "lucide-react"
import { useState, type ReactNode } from "react"
import { Link, useNavigate } from "react-router"
import { Header } from "@/components/shell/Header"
import { ErrorState, LoadingState, NotFound } from "@/components/states"
import { useSegmentParam } from "@/lib/segment"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Switch } from "@/components/ui/switch"
import type { FeedbackDetail } from "@/lib/api/client"
import { useDeleteReport, useReport, useSetSeen, type AgentMessage } from "@/lib/api/queries"
import { MessageList } from "@/features/session"
import { errorText, formatTimestamp } from "@/lib/format"

const STATUSES = ["complete", "queued", "streaming", "error", "cancelled", "interrupted"]

const isStr = (v: unknown): v is string => typeof v === "string"
const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null
const allStr = (v: unknown): boolean => Array.isArray(v) && v.every(isStr)

/** True when `part` holds what MessageList reads for its type. */
function validPart(part: unknown): boolean {
  if (!isRecord(part)) return false
  switch (part.type) {
    case "text":
      return part.text === undefined || isStr(part.text)
    case "tool-call":
    case "run-ref":
    case "report-ref":
      return isStr(part.name)
    case "change-card":
      return Array.isArray(part.files) && isStr(part.from_tree) && isStr(part.to_tree)
    case "chart":
    case "chart-ref":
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

function Report({ report }: { report: FeedbackDetail }) {
  const navigate = useNavigate()
  const setSeen = useSetSeen(report.id)
  const remove = useDeleteReport()
  const [confirming, setConfirming] = useState(false)
  const {
    client_errors: clientErrors = [],
    client_warnings: clientWarnings = [],
    api_failures: apiFailures = [],
    environment,
    snapshot,
  } = report.diagnostics
  const actionError = setSeen.error ?? remove.error

  return (
    <div className="flex flex-col gap-4 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="outline">{report.kind}</Badge>
        <span className="font-mono text-xs">{report.service_name}</span>
        <Badge variant={report.trusted ? "secondary" : "outline"}>{report.trusted ? "trusted" : "untrusted"}</Badge>
        <span className="text-sm text-muted-foreground">{formatTimestamp(report.received_at)}</span>
        <label className="ml-auto flex items-center gap-2 text-sm">
          Seen
          <Switch
            checked={report.seen}
            disabled={setSeen.isPending}
            onCheckedChange={(seen) => setSeen.mutate(seen)}
          />
        </label>
        <Button variant="outline" size="sm" onClick={() => setConfirming(true)}>
          <Trash2 className="size-4" />
          Delete
        </Button>
      </div>
      {actionError && (
        <p role="alert" className="text-sm text-destructive">
          {errorText(actionError)}
        </p>
      )}
      <Section title="Comment">
        <p className="text-sm whitespace-pre-wrap">{report.comment}</p>
        {report.contact && <p className="text-sm text-muted-foreground">Contact: <span className="text-foreground">{report.contact}</span></p>}
      </Section>
      {report.has_spans && report.session_id && (
        <Link to={`/sessions/${encodeURIComponent(report.session_id)}`} className="w-fit text-sm underline">
          Open session {report.session_id}
        </Link>
      )}
      {(report.image_urls ?? []).length > 0 && (
        <Section title="Images">
          <div className="flex flex-wrap gap-2">
            {(report.image_urls ?? []).map((url, i) => (
              <img
                key={url}
                src={url}
                alt={`Attachment ${i + 1}`}
                className="max-h-64 max-w-full rounded-md border border-border"
              />
            ))}
          </div>
        </Section>
      )}
      <Section title="Context">
        <Pairs rows={Object.entries(report.context)} />
      </Section>
      {environment && <Environment env={environment} />}
      <ClientMessages title="Client errors" entries={clientErrors} />
      <ClientMessages title="Client warnings" entries={clientWarnings} />
      {apiFailures.length > 0 && (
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
              {apiFailures.map((f, i) => (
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
      )}
      {!report.has_spans && snapshot && <Snapshot snapshot={snapshot} />}
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete report?</DialogTitle>
            <DialogDescription>This removes the report and its images for good.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <DialogClose render={<Button variant="outline" />}>Cancel</DialogClose>
            <Button
              variant="destructive"
              disabled={remove.isPending}
              onClick={() =>
                remove.mutate(report.id, {
                  onSuccess: () => navigate("/inbox"),
                  onSettled: () => setConfirming(false),
                })
              }
            >
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

export function InboxDetailPage() {
  const id = useSegmentParam("id")
  if (id === null) return <NotFound />
  return <InboxDetail id={id} />
}

function InboxDetail({ id }: { id: string }) {
  const { data: report, error, isError, refetch } = useReport(id)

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
      <div className="flex-1 overflow-auto">
        {report ? (
          <Report report={report} />
        ) : isError ? (
          <ErrorState error={error} refetch={refetch} />
        ) : (
          <LoadingState label="Loading report…" />
        )}
      </div>
    </div>
  )
}
