import { useEffect } from "react"
import { useBoards, useRun } from "@/lib/api/queries"
import type { ScopeKind } from "@/lib/api/types"
import { observe, tabKey, type DescriptorOf, type TabDescriptor, type TabKindId } from "@/workspace"

/** One board section of a tab and the board it reads, or null when there is none to read. */
export type SectionView = readonly [section: string, view: { kind: ScopeKind; id: string } | null]

/** Feeds each section's board entry ids to the attention store, kept off the boards barrel so the lazy chunk skips the board view. */
export function useBoardWatch(desc: TabDescriptor, views: readonly SectionView[]): void {
  const boards = useBoards(
    desc.projectId,
    views.map(([, view]) => view),
  )
  const ids = boards.map((b) => (b.data ? b.data.figures.map((f) => f.entry_id) : null))
  // The ids and sections are fresh arrays each render, so the effect keys on their content.
  const signature = JSON.stringify(ids)
  const sections = views.map(([section]) => section).join(",")
  useEffect(() => {
    const key = tabKey(desc)
    const seen = JSON.parse(signature) as (string[] | null)[]
    sections.split(",").forEach((section, i) => {
      const entries = seen[i]
      if (entries) observe(key, section, entries)
    })
  }, [signature, sections, desc])
}

type Rows = {
  [K in TabKindId]?: (desc: DescriptorOf<K>) => readonly SectionView[]
}

function useNetworkViews(desc: DescriptorOf<"network">): readonly SectionView[] {
  return [["results", { kind: "results", id: desc.path }]]
}

function useInputsViews(desc: DescriptorOf<"inputs">): readonly SectionView[] {
  return [["inputs", { kind: "inputs", id: desc.run }]]
}

function useFileViews(desc: DescriptorOf<"file">): readonly SectionView[] {
  return [["figure", { kind: "figure", id: desc.path }]]
}

function useRunViews(desc: DescriptorOf<"run">): readonly SectionView[] {
  const { data: run } = useRun(desc.runId, { throwOnError: false })
  // An inputs board is keyed by the run's folder, so a run with none has no board to read.
  const folder = run?.run_folder
  return [
    ["inputs", folder ? { kind: "inputs", id: folder } : null],
    ["compare", { kind: "compare", id: desc.runId }],
  ]
}

/** The board sections each tab kind carries. A watcher's kind never changes, so a row may call hooks. */
const ROWS: Rows = {
  network: useNetworkViews,
  inputs: useInputsViews,
  run: useRunViews,
  file: useFileViews,
}

export default function Watch({ desc }: { desc: TabDescriptor }) {
  const rows = ROWS[desc.kind] as (d: TabDescriptor) => readonly SectionView[]
  useBoardWatch(desc, rows(desc))
  return null
}
