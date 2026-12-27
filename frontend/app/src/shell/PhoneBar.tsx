/** The slim bar below `md`: in a project the menu, title and place switch, elsewhere the rail's entries. */
import { Menu, MessageSquare, PanelsTopLeft } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { ChatTitle } from "@/features/assistant"
import { useProject } from "@/lib/api/queries"
import { useLayoutStore } from "@/workspace"
import { listTabs } from "@/workspace/layout/model"
import { useChatShowing } from "@/workspace/use-chat-showing"
import { RailNav } from "./Rail"
import { usePageScope } from "./scope"
import { useShellStore } from "./store"

export function PhoneBar() {
  const scope = usePageScope()
  return (
    <header className="flex h-11 shrink-0 items-center gap-1 print:hidden">
      {scope.kind === "project" ? (
        <ProjectBar projectId={scope.projectId} />
      ) : (
        <RailNav orientation="horizontal" />
      )}
    </header>
  )
}

function ProjectBar({ projectId }: { projectId: string }) {
  const drawerOpen = useShellStore((s) => s.drawerOpen)
  const chatShowing = useChatShowing()
  // The switch stays without a tab, so the bar does not jump on the first one.
  const chatOnly = useLayoutStore((s) => s.chatOnly)
  const tabs = useLayoutStore((s) => {
    const slice = s.projects[projectId]
    return slice ? listTabs(slice.history.present).length : 0
  })
  const { data: project } = useProject(projectId, { throwOnError: false })

  return (
    <>
      <IconButton
        label="Open sidebar"
        side="bottom"
        aria-haspopup="dialog"
        aria-expanded={drawerOpen}
        onClick={() => useShellStore.getState().openDrawer(projectId)}
      >
        <Menu className="size-4.5" />
      </IconButton>
      <div className="flex min-w-0 flex-1 items-center px-1.5 text-panel font-semibold">
        {chatShowing ? (
          <ChatTitle projectId={projectId} />
        ) : (
          <span className="truncate">{project?.name}</span>
        )}
      </div>
      <ToggleGroup
        aria-label="Show"
        variant="segmented"
        value={[chatShowing ? "chat" : "editor"]}
        // Pressing the active item reports an empty value.
        onValueChange={([view]) => {
          if (view === "chat" || view === "editor") useLayoutStore.getState().setMobileView(view)
        }}
        className="shrink-0"
      >
        <ToggleGroupItem value="chat" size="sm">
          <MessageSquare />
          Chat
        </ToggleGroupItem>
        <ToggleGroupItem
          value="editor"
          size="sm"
          aria-label={`Tabs, ${tabs} open`}
          disabled={chatOnly}
        >
          <PanelsTopLeft />
          Tabs
          <span className="tabular-nums">{tabs}</span>
        </ToggleGroupItem>
      </ToggleGroup>
    </>
  )
}
