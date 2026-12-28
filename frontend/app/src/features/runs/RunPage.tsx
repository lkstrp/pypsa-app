import { Play } from "lucide-react"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { useAuth } from "@/lib/stores/auth"
import { useRun } from "@/lib/api/queries"
import { DetailSkeleton } from "@/components/skeletons"
import { KINDS, TabPage, useDescriptor } from "@/workspace"

/** A run's tab, for watching it next to its project's other artifacts. */
export default function RunPage() {
  const runId = useDescriptor("run").runId
  const { runsEnabled, execEnabled, mode } = useAuth()
  // Hooks run before the guards below, so the id is withheld rather than the
  // call skipped: with runs off the page shows no run, so none is read.
  const { data: run } = useRun(runsEnabled ? runId : undefined)

  if (mode === "loading") return <DetailSkeleton />
  if (!runsEnabled)
    return (
      <div className="p-4">
        <Empty className="flex-none border-0">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Play />
            </EmptyMedia>
            <EmptyTitle>{execEnabled ? "Runs unavailable" : "Code execution is off"}</EmptyTitle>
            <EmptyDescription>
              {execEnabled ? "Runs are not enabled on this server." : "An operator can turn it on."}
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      </div>
    )

  if (!run) return <DetailSkeleton />

  return <TabPage kind={KINDS.run} entity={run} />
}
