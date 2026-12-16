/**
 * The one tabbed surface of the app, mounted under a project. The stage of
 * panes on the left, the chat on the right. The project's items live in the
 * Library flyout. Everything else in the app is an ordinary routed page.
 */
import { useState, type ReactNode } from "react"
import { useParams } from "react-router"
import { Stage } from "./stage"
import { UrlSync } from "./UrlSync"
import { WorkspaceFrame } from "./WorkspaceFrame"
import { WorkspaceTitle } from "./WorkspaceTitle"
import { NotFound } from "@/components/NotFound"
import { QueryBoundary } from "@/components/QueryBoundary"
import { removeProject } from "./close"

export default function WorkspaceShell({
  chat,
  empty,
}: {
  chat: (projectId: string, opts: { fill: boolean }) => ReactNode
  /** What the stage shows while no tab is open. */
  empty?: (projectId: string) => ReactNode
}) {
  const { projectId } = useParams()
  // The stage reports when its panels have measured, which lets UrlSync write.
  const [settled, setSettled] = useState(0)

  return (
    // A project that 404s has no workspace left to keep.
    <QueryBoundary
      resetKey={projectId}
      onNotFound={() => projectId && removeProject(projectId)}
      notFound={<NotFound variant="link" />}
    >
      <div className="flex h-full flex-col">
        <UrlSync settled={settled} />
        <WorkspaceTitle />
        {projectId && (
          <WorkspaceFrame chat={({ fill }) => chat(projectId, { fill })} hasEmpty={!!empty}>
            <Stage onSettled={() => setSettled((n) => n + 1)} empty={empty?.(projectId)} />
          </WorkspaceFrame>
        )}
      </div>
    </QueryBoundary>
  )
}
