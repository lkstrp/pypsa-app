import { TopicTiles, useStartChat } from "@/features/assistant"
import { useAgentTopics, useProject } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { useAuth } from "@/lib/stores/auth"

/** Study-topic tiles that start an assistant session. Renders nothing without topics. */
export function TopicStarters({ projectId }: { projectId: string }) {
  const { data: project } = useProject(projectId)
  const { data: topics = [] } = useAgentTopics()
  const { start, sending } = useStartChat(projectId)
  const { agent, mode, pixiAvailable } = useAuth()
  // A topic started with no model or pixi leaves a session that hides the setup gate.
  const assistantReady = mode === "loading" || (agent !== "unconfigured" && pixiAvailable)

  if (topics.length === 0) return null
  return (
    // Below md the tiles widen to the card's padding, while the caption stays in line with the rows.
    <section className="flex flex-col gap-2 px-1 md:px-5">
      <h2 className="px-4 text-xs font-medium text-muted-foreground md:px-0">Ask the assistant</h2>
      <TopicTiles
        topics={topics}
        picked={null}
        tone="pane"
        disabled={sending || !assistantReady || !project || !canEdit(project.effective_role)}
        onPick={(id) => {
          if (id) void start({ content: "" }, id)
        }}
      />
    </section>
  )
}
