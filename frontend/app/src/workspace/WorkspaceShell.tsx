/**
 * The one tabbed surface of the app, mounted under a project.
 */
import { useLayoutEffect, useState, type ReactNode } from "react"
import { useParams } from "react-router"
import { useChatOnlyState } from "./chat-only"
import { useLayoutStore } from "./layout/store"
import { PaneSkeleton } from "./stage/PaneSkeleton"
import { Stage } from "./stage"
import { UrlSync } from "./UrlSync"
import { WorkspaceFrame } from "./WorkspaceFrame"
import { WorkspaceTitle } from "./WorkspaceTitle"
import { NotFound } from "@/components/NotFound"
import { QueryBoundary } from "@/components/QueryBoundary"
import { ShellCard, ShellCardBody } from "@/components/ui/shell-card"
import { isNotFound } from "@/lib/api/errors"
import { removeProject } from "./close"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useShortcut } from "@/lib/shortcuts/dispatch"
import { toggleChatHidden, toggleInspector } from "./actions"

type Slots = {
  assistant: (projectId: string | undefined) => ReactNode
  home: (projectId: string) => ReactNode
}

/** Inside the boundary, so a project query that throws is handled by it. */
function Workspace({ assistant, home, projectId }: Slots & { projectId: string | undefined }) {
  // The stage reports when its panels have measured, which lets UrlSync write.
  const [settled, setSettled] = useState(0)
  const mode = useChatOnlyState(projectId)
  const chatOnly = mode === "chat-only"
  const mobile = useIsMobile()
  useShortcut("chat.toggle", toggleChatHidden, !chatOnly && !mobile)
  useShortcut("inspector.toggle", toggleInspector, !mobile)
  useLayoutEffect(() => {
    useLayoutStore.getState().setChatOnly(chatOnly)
    return () => useLayoutStore.getState().setChatOnly(false)
  }, [chatOnly])

  return (
    <div className="flex h-full flex-col">
      {projectId && (
        <>
          <UrlSync settled={settled} />
          <WorkspaceTitle />
        </>
      )}
      <WorkspaceFrame assistant={assistant(projectId)} chatOnly={chatOnly}>
        {!chatOnly && (
          <Stage
            onSettled={() => setSettled((n) => n + 1)}
            empty={mode === "pending" ? <PaneSkeleton /> : home(projectId!)}
          />
        )}
      </WorkspaceFrame>
    </div>
  )
}

export default function WorkspaceShell(slots: Slots) {
  const { projectId } = useParams()
  return (
    // A project that 404s has no workspace left to keep.
    <QueryBoundary
      resetKey={projectId}
      onNotFound={() => projectId && removeProject(projectId)}
      notFound={<NotFound variant="link" framed />}
      frame={(fallback, error) =>
        // NotFound brings its own card.
        isNotFound(error) ? (
          fallback
        ) : (
          <ShellCard className="min-h-0 flex-1">
            <ShellCardBody className="overflow-y-auto">{fallback}</ShellCardBody>
          </ShellCard>
        )
      }
    >
      <Workspace {...slots} projectId={projectId} />
    </QueryBoundary>
  )
}
