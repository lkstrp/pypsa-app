/**
 * The one tabbed surface of the app, mounted under a project. The stage of
 * panes on the left, the assistant column on the right. The project's items
 * live in the Library flyout. Everything else in the app is an ordinary routed page.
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
import { removeProject } from "./close"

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
      notFound={<NotFound variant="link" />}
    >
      <Workspace {...slots} projectId={projectId} />
    </QueryBoundary>
  )
}
