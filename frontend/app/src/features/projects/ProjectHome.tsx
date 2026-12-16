import { TopicTiles, useStartChat } from "@/features/assistant"
import { Kbd } from "@/components/ui/kbd"
import { KEYS } from "@/lib/keys"
import { canEdit } from "@/lib/roles"
import { useAgentTopics, useProject } from "@/lib/api/queries"
import { useAuth } from "@/stores/auth"

/** What an empty stage shows: project name, palette hint and study-topic starters. */
export default function ProjectHome({ projectId }: { projectId: string }) {
  const { data: project } = useProject(projectId)
  const { data: topics = [] } = useAgentTopics()
  const { start, sending } = useStartChat(projectId)
  const { agent, mode, pixiAvailable } = useAuth()
  // A topic started with no model or pixi leaves a session that hides the setup gate.
  const assistantReady = mode === "loading" || (agent !== "unconfigured" && pixiAvailable)

  return (
    <div className="mx-auto flex h-full w-full max-w-2xl flex-col items-center justify-center gap-6 p-6 text-center">
      <div className="flex flex-col items-center gap-2">
        <h1 className="text-sm font-semibold">{project?.name}</h1>
        <p className="text-sm text-muted-foreground">
          Open a network, map or report with <Kbd>{KEYS.palette}</Kbd>, or ask the assistant.
        </p>
      </div>
      <TopicTiles
        topics={topics}
        picked={null}
        disabled={sending || !assistantReady || !project || !canEdit(project.effective_role)}
        onPick={(id) => {
          if (id) void start({ content: "" }, null, id)
        }}
      />
    </div>
  )
}
