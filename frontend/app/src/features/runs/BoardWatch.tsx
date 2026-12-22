import { useEffect } from "react"
import { useBoard, useRun } from "@/lib/api/queries"
import { observe, tabKey } from "@/workspace"
import type { RunDescriptor } from "./kind"

/**
 * Feeds the run's board entry ids to the attention store; renders nothing. It stays off the
 * boards barrel so the lazy watcher chunk does not pull in the board view.
 */
export default function RunWatch({ desc }: { desc: RunDescriptor }) {
  const { data: run } = useRun(desc.runId, { throwOnError: false })
  // An inputs board is keyed by the run's folder, so a run with none has no board to read.
  const { data } = useBoard(desc.projectId, "inputs", run?.run_folder ?? "", {
    throwOnError: false,
    enabled: !!run?.run_folder,
  })
  useEffect(() => {
    if (data) {
      observe(
        tabKey(desc),
        "inputs",
        data.figures.map((f) => f.entry_id),
      )
    }
  }, [data, desc])
  const { data: compare } = useBoard(desc.projectId, "compare", desc.runId, {
    throwOnError: false,
  })
  useEffect(() => {
    if (compare) {
      observe(
        tabKey(desc),
        "compare",
        compare.figures.map((f) => f.entry_id),
      )
    }
  }, [compare, desc])
  return null
}
