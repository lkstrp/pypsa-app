/** The Session page, owning the selected turn and span as plain view state. */
import { useState } from "react"
import { Link, useLocation } from "react-router"
import { Badge } from "@/components/ui/badge"
import { Header } from "@/components/shell/Header"
import { ErrorState, NotFound } from "@/components/states"
import { useSegmentParam } from "@/lib/segment"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { ApiError } from "@/lib/api/client"
import { useConversation, useSessionDetail, type SessionOpener } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { ArtifactsTab } from "./ArtifactsTab"
import { OutcomeChip } from "@/components/OutcomeChip"
import { Composer } from "./Composer"
import { ConversationTab } from "./ConversationTab"
import { GraphTab } from "./graph/GraphTab"
import type { TraceRef } from "./graph/StepDetail"
import { PromptTab } from "./PromptTab"
import { RecordPanel } from "./RecordPanel"
import { RunsTab } from "./RunsTab"
import { Timeline } from "./Timeline"
import { TraceTab } from "./TraceTab"
import { useLiveSpans, type LiveStatus } from "./useLiveSpans"

const LIVE_LABEL: Record<LiveStatus, string> = {
  connecting: "connecting",
  live: "live",
  closed: "disconnected",
}

const LIVE_DOT_CLASSNAME: Record<LiveStatus, string> = {
  connecting: "bg-muted-foreground/40",
  live: "bg-success",
  closed: "bg-destructive",
}

function LiveChip({ status }: { status: LiveStatus }) {
  return (
    <Badge variant="outline" className="gap-1.5">
      <span className={cn("size-1.5 rounded-full", LIVE_DOT_CLASSNAME[status])} />
      {LIVE_LABEL[status]}
    </Badge>
  )
}

export function SessionPage() {
  const id = useSegmentParam("sessionId")
  if (id === null) return <NotFound />
  return <SessionView id={id} />
}

function SessionView({ id }: { id: string }) {
  const location = useLocation()
  const opener = (location.state as { opener?: SessionOpener } | null)?.opener

  const { data: detail, error: detailError, refetch: refetchDetail } = useSessionDetail(id)
  const { data: conversation, error: conversationError, refetch: refetchConversation } = useConversation(id)
  const liveStatus = useLiveSpans(id)
  // A session the viewer just created has no spans, so its conversation is a 404
  // until the opener lands; the composer still has to mount to send it.
  const awaitingFirstTurn = conversationError instanceof ApiError && conversationError.status === 404 && !!detail?.can_act

  const turns = conversation?.turns
  const [selectedIndex, setSelectedIndex] = useState<number | undefined>(undefined)
  const [selectedSpanId, setSelectedSpanId] = useState<string | undefined>(undefined)
  const [scrollRequest, setScrollRequest] = useState<{ index: number; nonce: number } | undefined>(undefined)
  const [tab, setTab] = useState("conversation")
  const [pickedStep, setPickedStep] = useState<{ sessionId: string; stepId: string } | undefined>(undefined)

  const selectedTurn = (selectedIndex !== undefined && turns?.find((turn) => turn.index === selectedIndex)) || turns?.at(-1)
  const selectedMessageId = selectedTurn?.message_id ?? undefined

  // A live update can move the default turn, so reset the span selection during render.
  const [spanResetKey, setSpanResetKey] = useState(selectedMessageId)
  if (selectedMessageId !== spanResetKey) {
    setSpanResetKey(selectedMessageId)
    setSelectedSpanId(undefined)
  }

  const selectTurn = (index: number) => {
    setSelectedIndex(index)
    setSelectedSpanId(undefined)
    setScrollRequest((prev) => ({ index, nonce: (prev?.nonce ?? 0) + 1 }))
  }

  const openTrace = ({ message_id, span_id }: TraceRef) => {
    const turn = turns?.find((t) => t.message_id === message_id)
    if (!turn) return
    selectTurn(turn.index)
    // The reset key moves with the turn, or the render would drop the span.
    setSpanResetKey(message_id)
    setSelectedSpanId(span_id)
    setTab("trace")
  }

  return (
    <div className="flex h-full flex-col">
      <Header
        breadcrumb={
          <>
            <Link to="/sessions" className="text-muted-foreground hover:text-foreground">
              Sessions
            </Link>
            <span className="text-muted-foreground">›</span>
            <span className="min-w-0 truncate font-mono">{detail?.row.name ?? id}</span>
          </>
        }
      >
        <LiveChip status={liveStatus} />
        {detail && (
          <>
            <Badge variant="secondary">{detail.row.source}</Badge>
            <OutcomeChip outcome={detail.row.outcome} />
            {detail.record.model && (
              <Badge variant="outline" className="font-mono">
                {detail.record.model}
              </Badge>
            )}
            {detail.row.batch && <Badge variant="secondary">{detail.row.batch}</Badge>}
          </>
        )}
      </Header>
      {detailError && !detail ? (
        <ErrorState error={detailError} refetch={refetchDetail} />
      ) : conversationError && !conversation && !awaitingFirstTurn ? (
        <ErrorState error={conversationError} refetch={refetchConversation} />
      ) : (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-x-hidden md:flex-row">
          <Timeline turns={turns ?? []} selectedIndex={selectedTurn?.index} onSelect={selectTurn} />
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            <Tabs value={tab} onValueChange={(v) => v && setTab(v)} className="flex min-h-0 min-w-0 flex-1 flex-col">
              <TabsList variant="line" className="w-full shrink-0 justify-start overflow-x-auto rounded-none border-b border-border px-2">
                <TabsTrigger value="conversation">Conversation</TabsTrigger>
                <TabsTrigger value="trace">Trace</TabsTrigger>
                <TabsTrigger value="graph">Graph</TabsTrigger>
                <TabsTrigger value="prompt">Prompt</TabsTrigger>
                <TabsTrigger value="artifacts">Artifacts</TabsTrigger>
                <TabsTrigger value="runs">Runs</TabsTrigger>
              </TabsList>
              <TabsContent value="conversation" className="min-h-0 flex-1">
                {conversation ? (
                  <ConversationTab conversation={conversation} scrollRequest={scrollRequest} />
                ) : awaitingFirstTurn ? (
                  <p className="p-4 text-sm text-muted-foreground">No turns yet.</p>
                ) : (
                  <p className="p-4 text-sm text-muted-foreground">Loading conversation…</p>
                )}
              </TabsContent>
              <TabsContent value="trace" className="min-h-0 flex-1">
                <TraceTab
                  sessionId={id}
                  messageId={selectedMessageId}
                  selectedSpanId={selectedSpanId}
                  onSelectSpan={setSelectedSpanId}
                />
              </TabsContent>
              <TabsContent value="graph" className="min-h-0 flex-1">
                <GraphTab
                  sessionId={id}
                  pickedStepId={pickedStep?.sessionId === id ? pickedStep.stepId : undefined}
                  onPickStep={(stepId) => setPickedStep({ sessionId: id, stepId })}
                  onOpenTrace={openTrace}
                />
              </TabsContent>
              <TabsContent value="prompt" className="min-h-0 flex-1">
                <PromptTab sessionId={id} messageId={selectedMessageId} turnIndex={selectedTurn?.index} />
              </TabsContent>
              <TabsContent value="artifacts" className="min-h-0 flex-1">
                <ArtifactsTab sessionId={id} />
              </TabsContent>
              <TabsContent value="runs" className="min-h-0 flex-1">
                <RunsTab sessionId={id} onSelectTurn={selectTurn} />
              </TabsContent>
            </Tabs>
            {detail?.can_act && <Composer sessionId={id} opener={opener} selectedTurn={selectedTurn} />}
          </div>
          {detail && <RecordPanel detail={detail} />}
        </div>
      )}
    </div>
  )
}
