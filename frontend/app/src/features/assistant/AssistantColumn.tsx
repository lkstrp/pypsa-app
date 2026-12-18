/** The assistant column of a project workspace, scoped to that project's sessions. */
import { useNavigate } from "react-router"
import { History, Loader2, MessageSquare, Settings, TriangleAlert } from "lucide-react"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { QueryBoundary } from "@/components/QueryBoundary"
import { IconButton } from "@/components/icon-button"
import { revealChartRef } from "@/features/boards"
import { layoutCallbacks } from "@/workspace"
import { ChatHistoryPopover } from "./ChatHistoryPopover"
import { ChatPane } from "./ChatPane"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { NewChatComposer } from "./NewChatComposer"
import { PromptInput } from "./PromptInput"
import { useProject, useSessionView } from "@/lib/api/queries"
import { modelsTarget } from "@/lib/model-names"
import { canEdit } from "@/lib/roles"
import { openSettings } from "@/lib/stores/dialogs"
import { useAuth } from "@/lib/stores/auth"
import { Skeleton } from "@/components/ui/skeleton"
import { AssistantHeader } from "./AssistantHeader"
import { assistantGate } from "./gate"
import { useActiveSessions, useProjectSessions } from "./sessions"
import { assistantStatus, type AssistantStatus } from "./thread"

const READY: AssistantStatus = { phrase: "ready", busy: false }

/** Boundary around the column's reads, so a missing session never reaches the workspace boundary that removes the project. */
export default function AssistantColumn({ projectId }: { projectId: string }) {
  const choice = useActiveSessions((s) => s.activeSessions[projectId])
  return (
    <div className="flex h-full min-h-0 flex-col text-ground-foreground">
      <QueryBoundary
        resetKey={`${projectId}:${choice}`}
        className="min-h-0 flex-1"
        notFound={<SessionGone projectId={projectId} />}
      >
        <ColumnBody projectId={projectId} />
      </QueryBoundary>
    </div>
  )
}

function SessionGone({ projectId }: { projectId: string }) {
  const startNewChat = useActiveSessions((s) => s.startNewChat)
  return (
    <div className="flex h-full min-h-0 flex-col">
      <AssistantHeader status={READY} />
      <Empty className="border-0">
        <EmptyHeader>
          <EmptyMedia variant="round">
            <MessageSquare className="size-4 text-muted-foreground" />
          </EmptyMedia>
          <EmptyTitle className="font-semibold">This chat is no longer available</EmptyTitle>
          <EmptyDescription>It may have been deleted.</EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button variant="outline" onClick={() => startNewChat(projectId)}>
            Start chat
          </Button>
        </EmptyContent>
      </Empty>
    </div>
  )
}

function ColumnLoading() {
  return (
    <div className="flex flex-col gap-2.5 px-3.5 pt-3.5" data-testid="panel-loading">
      <Skeleton variant="ground" className="h-2.5 w-7/10" />
      <Skeleton variant="ground" className="h-2.5 w-11/12" />
      <Skeleton variant="ground" className="h-2.5 w-27/50" />
    </div>
  )
}

function ColumnBody({ projectId }: { projectId: string }) {
  const { agent, mode, modelManagement, pixiAvailable } = useAuth()
  const navigate = useNavigate()
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)
  const startNewChat = useActiveSessions((s) => s.startNewChat)
  const { data: project } = useProject(projectId)
  // A viewer may read every session in the project but starts none of their own.
  const canStartSession = !project || canEdit(project.effective_role)
  const { sessions, activeId } = useProjectSessions(projectId)
  const active = sessions?.find((s) => s.id === activeId)
  // The stream-patched view carries the live reply and monitors without a refetch.
  const { data: view } = useSessionView(activeId ?? undefined, projectId, {
    onChartRef: revealChartRef,
    ...(activeId ? layoutCallbacks(projectId, activeId) : {}),
  })

  if (mode === "loading") return null

  const gate = assistantGate({
    agent,
    pixiAvailable,
    modelManagement,
    list: sessions?.length ? "some" : sessions ? "empty" : "pending",
  })
  const status = assistantStatus({
    messages: view?.messages ?? [],
    monitors: view?.monitors ?? [],
    gated: gate.kind === "gate",
  })
  const headerAction = (
    <>
      <ChatHistoryPopover
        sessions={sessions ?? []}
        activeId={active?.id}
        canEdit={canStartSession}
        trigger={
          <IconButton label="History" variant="muted">
            <History className="size-4" />
          </IconButton>
        }
        onSelect={(id) => setActiveSession(projectId, id)}
        onNewChat={() => startNewChat(projectId)}
      />
    </>
  )

  // Until the list loads, whether the gate applies is unknown, so neither it nor the history shows.
  if (gate.kind === "undecided" || (gate.kind === "none" && activeId === undefined))
    return (
      <div className="flex h-full min-h-0 flex-col">
        <AssistantHeader
          status={status}
          statusSlot={
            <Loader2
              role="status"
              aria-label="Loading"
              className="size-3 animate-spin text-ground-muted"
            />
          }
        />
        <ColumnLoading />
      </div>
    )

  if (gate.kind === "gate") {
    const { model } = gate
    return (
      <div className="flex h-full min-h-0 flex-col">
        <AssistantHeader status={status} action={headerAction} />
        <Empty className="border-0">
          {model && (
            <EmptyHeader>
              <EmptyMedia variant="round">
                <Settings className="size-4 text-muted-foreground" />
              </EmptyMedia>
              <EmptyTitle className="font-semibold">{model.title}</EmptyTitle>
              <EmptyDescription>{model.description}</EmptyDescription>
            </EmptyHeader>
          )}
          {model?.action && modelManagement && (
            <EmptyContent>
              <Button
                variant="outline"
                onClick={() => {
                  const target = modelsTarget(modelManagement)
                  if (target.kind === "dialog") openSettings(target.section)
                  else navigate(target.to)
                }}
              >
                {model.action}
              </Button>
            </EmptyContent>
          )}
          {gate.pixi && (
            <EmptyContent>
              <Alert variant="destructive" className="text-left">
                <TriangleAlert />
                <AlertTitle>pixi not found</AlertTitle>
                <AlertDescription>
                  The assistant needs pixi to run workflows.{" "}
                  <a href="https://pixi.sh/latest/installation/" target="_blank" rel="noreferrer">
                    Install pixi
                  </a>
                  , then restart the app.
                </AlertDescription>
              </Alert>
            </EmptyContent>
          )}
        </Empty>
        <div className="shrink-0 px-2 pt-1.5 pb-2">
          <PromptInput
            className="w-full"
            disabled
            value=""
            onChange={() => {}}
            onSubmit={() => {}}
            status="ready"
            onStop={() => {}}
            placeholder={model ? "No working model yet" : "Assistant unavailable"}
            hint={
              model && (
                <ModelSettingsHint link="Manage models" ask="Ask an admin to enable a model" />
              )
            }
          />
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <AssistantHeader status={status} action={headerAction} />
      <QueryBoundary resetKey={activeId ?? projectId} className="min-h-0 flex-1">
        {activeId ? (
          <ChatPane key={activeId} sessionId={activeId} projectId={projectId} view={view} />
        ) : (
          <NewChatComposer
            // The shell survives a project switch, so keying reseeds the composer from the new project's draft.
            key={projectId}
            projectId={projectId}
          />
        )}
      </QueryBoundary>
    </div>
  )
}
