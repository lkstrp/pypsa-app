/** The assistant column of a project workspace, scoped to that project's sessions. */
import { useEffect, useState, type ReactNode } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { useNavigate } from "react-router"
import {
  ChevronDown,
  History,
  MessageSquare,
  Settings,
  SquarePen,
  TriangleAlert,
} from "lucide-react"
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
import { RenameInput } from "@/components/rename-input"
import { layoutCallbacks, reveal, setTurnUndoer, useChatOnly, useLayoutStore } from "@/workspace"
import { undoTurn } from "./undo-turn"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { cn } from "@/lib/utils"
import { useDocumentTitle } from "@/lib/document-title"
import { ChatHistoryPopover, type ChatHistorySession } from "./ChatHistoryPopover"
import { ChatPane } from "./ChatPane"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { NewChatComposer } from "./NewChatComposer"
import { PromptInput } from "./PromptInput"
import { SessionMenu } from "./SessionMenu"
import { useStartChat } from "./start-chat"
import {
  useCancelAgentSession,
  useProject,
  useSessionView,
  useUpdateAgentSession,
} from "@/lib/api/queries"
import { modelsTarget } from "@/lib/model-names"
import { canEdit } from "@/lib/roles"
import { openSettings } from "@/lib/stores/dialogs"
import { useAuth } from "@/lib/stores/auth"
import { useShortcut } from "@/lib/shortcuts/dispatch"
import { Skeleton } from "@/components/ui/skeleton"
import { Surface } from "@/components/ui/surface"
import { AssistantHeader } from "./AssistantHeader"
import { assistantGate } from "./gate"
import { HiddenAgentStatus } from "./HiddenAgentStatus"
import { requestNewChat, useActiveSessions, useProjectSessions } from "./sessions"
import { assistantStatus, type AssistantStatus } from "./thread"
import { useResolvedMonitors } from "./live-work"
import { liveReply } from "./turn"

/** What Esc must leave to its own dismissal. */
const OPEN_OVERLAY = "[role=dialog], [role=menu], [role=listbox]"

const READY: AssistantStatus = { phrase: "ready", busy: false }

/** The column of a project, or without one the blank state whose first send creates it. */
export default function AssistantColumn({
  projectId,
  startFooter,
}: {
  projectId?: string
  /** Shown under the blank state's composer. */
  startFooter?: ReactNode
}) {
  return projectId ? (
    <ProjectColumn projectId={projectId} />
  ) : (
    <NewProjectColumn footer={startFooter} />
  )
}

function NewProjectColumn({ footer }: { footer?: ReactNode }) {
  const navigate = useNavigate()
  useDocumentTitle("New project")
  // The starter lives here, so a retry after a failed session create reuses the project it made.
  const chat = useStartChat()
  return (
    <div className="flex h-full min-h-0 flex-col text-foreground">
      <NewChatComposer
        chat={chat}
        hero
        footer={footer}
        onStarted={(id) => navigate(`/projects/${id}`, { replace: true })}
      />
    </div>
  )
}

/** The header's history popover and, unless `showNewChat` is false, the new-chat button. */
function HeaderActions({
  sessions,
  activeId,
  canStart,
  onSelect,
  onNewChat,
  showNewChat = true,
}: {
  sessions: ChatHistorySession[]
  activeId: string | undefined
  canStart: boolean
  onSelect: (id: string) => void
  onNewChat: () => void
  showNewChat?: boolean
}) {
  return (
    <>
      <ChatHistoryPopover
        sessions={sessions}
        activeId={activeId}
        canEdit={canStart}
        trigger={
          <IconButton label="History" variant="muted">
            <History className="size-4" />
          </IconButton>
        }
        onSelect={onSelect}
        onNewChat={onNewChat}
      />
      {showNewChat && (
        <IconButton
          label="New conversation"
          variant="muted"
          disabled={!canStart}
          onClick={onNewChat}
        >
          <SquarePen className="size-4" />
        </IconButton>
      )}
    </>
  )
}

/** Boundary around the column's reads, so a missing session never reaches the workspace boundary that removes the project. */
function ProjectColumn({ projectId }: { projectId: string }) {
  const choice = useActiveSessions((s) => s.activeSessions[projectId])
  // Above the boundary, so a caught error never unregisters the undo shortcut's turn undoer.
  const queryClient = useQueryClient()
  useEffect(() => {
    setTurnUndoer((turn) => undoTurn(queryClient, turn))
    return () => setTurnUndoer(null)
  }, [queryClient])
  return (
    <div className="flex h-full min-h-0 flex-col text-foreground">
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
            <MessageSquare />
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

/** The active session's name, with a chevron menu for an editor and plain text for a viewer. */
function SessionTitle({
  session,
  canEdit,
}: {
  session: ChatHistorySession | undefined
  canEdit: boolean
}) {
  const [renaming, setRenaming] = useState(false)
  const update = useUpdateAgentSession(session?.id ?? "")
  if (!session) return <span className="truncate">New chat</span>
  if (!canEdit) return <span className="truncate">{session.name}</span>
  // Keep the menu mounted during rename, or Base UI's focus-restore races autoFocus and a spurious blur cancels it.
  return (
    <>
      {renaming && (
        <RenameInput
          initial={session.name}
          label="Session name"
          onDone={(value) => {
            setRenaming(false)
            const name = value?.trim()
            if (name && name !== session.name) update.mutate({ name })
          }}
        />
      )}
      <span className={renaming ? "hidden" : "flex min-w-0"}>
        <SessionMenu
          session={session}
          onRename={() => setRenaming(true)}
          trigger={
            <Surface
              variant="inline"
              render={<button type="button" />}
              className="flex min-w-0 cursor-pointer items-center gap-1 focus-visible:outline-2 focus-visible:outline-ring"
            >
              <span className="truncate">{session.name}</span>
              <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            </Surface>
          }
        />
      </span>
    </>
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
  const chatOnly = useChatOnly()
  const chatHidden = useLayoutStore((s) => s.frame.chatHidden)
  const isMobile = useIsMobile()
  const setActiveSession = useActiveSessions((s) => s.setActiveSession)
  const startNewChat = useActiveSessions((s) => s.startNewChat)
  const { data: project } = useProject(projectId)
  // A viewer may read every session in the project but starts none of their own.
  const canStartSession = !project || canEdit(project.effective_role)
  const { sessions, activeId } = useProjectSessions(projectId)
  const active = sessions?.find((s) => s.id === activeId)
  // The stream-patched view carries the live reply and monitors without a refetch.
  const { data: view } = useSessionView(activeId ?? undefined, projectId, {
    onChartRef: (part) => reveal(part.address, part.project_id, { background: true }),
    ...(activeId ? layoutCallbacks(projectId, activeId) : {}),
  })

  const monitors = useResolvedMonitors(view?.monitors)

  const cancel = useCancelAgentSession(activeId ?? "")

  // Esc leaves a focused dialog, menu or popover to its own dismissal; a non-modal one open elsewhere does not block it.
  const replyLive = !!liveReply(view?.messages ?? [])
  useShortcut(
    "agent.stop",
    () => {
      if (document.activeElement?.closest(OPEN_OVERLAY)) return
      cancel.mutate()
    },
    replyLive,
  )
  useShortcut("chat.new", () => requestNewChat(projectId), canStartSession)

  if (mode === "loading") return null

  const gate = assistantGate({
    agent,
    pixiAvailable,
    modelManagement,
    list: sessions?.length ? "some" : sessions ? "empty" : "pending",
  })
  const status = assistantStatus({
    messages: view?.messages ?? [],
    monitors,
    gated: gate.kind === "gate",
  })
  // With no open chat the title and the new-chat button have nothing to act on.
  const title = activeId ? (
    <SessionTitle key={active?.id} session={active} canEdit={canStartSession} />
  ) : undefined
  const headerAction = (
    <HeaderActions
      sessions={sessions ?? []}
      activeId={active?.id}
      canStart={canStartSession}
      onSelect={(id) => setActiveSession(projectId, id)}
      onNewChat={() => startNewChat(projectId)}
      showNewChat={!!activeId}
    />
  )

  // Until the list loads, whether the gate applies is unknown, so neither it nor the history shows.
  if (gate.kind === "undecided" || (gate.kind === "none" && activeId === undefined))
    return (
      <div className="flex h-full min-h-0 flex-col">
        <AssistantHeader />
        <ColumnLoading />
      </div>
    )

  if (gate.kind === "gate") {
    const { model } = gate
    return (
      <div className="flex h-full min-h-0 flex-col">
        <AssistantHeader status={status} title={title} action={headerAction} />
        <Empty className="border-0">
          {model && (
            <EmptyHeader>
              <EmptyMedia variant="round">
                <Settings />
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
        <div
          className={cn(
            "shrink-0 px-2 pt-1.5 pb-2 md:px-3.5",
            chatOnly && "mx-auto w-full max-w-160",
          )}
        >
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
      <AssistantHeader status={status} title={title} action={headerAction} />
      <QueryBoundary resetKey={activeId ?? projectId} className="min-h-0 flex-1">
        {activeId ? (
          <ChatPane
            key={activeId}
            sessionId={activeId}
            projectId={projectId}
            view={view}
            monitors={monitors}
          />
        ) : (
          <NewChatComposer
            // The shell survives a project switch, so keying reseeds the composer from the new project's draft.
            key={projectId}
            projectId={projectId}
            hero={chatOnly}
          />
        )}
      </QueryBoundary>
      {!isMobile && chatHidden && !chatOnly && status.busy && (
        <HiddenAgentStatus
          status={status}
          // Cancel only stops open turns, so a session that only watches a run has nothing to stop.
          onStop={liveReply(view?.messages ?? []) ? () => cancel.mutate() : undefined}
        />
      )}
    </div>
  )
}
