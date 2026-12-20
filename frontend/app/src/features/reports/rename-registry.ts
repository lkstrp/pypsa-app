/** The open report editors' rename committers by report id, kept out of `use-report-doc` so the kind avoids pulling the editor into the main bundle. */
import { create } from "zustand"

export const useReportRenamers = create<{ renamers: Record<string, (name: string) => void> }>(
  () => ({ renamers: {} }),
)

export function registerReportRenamer(id: string, rename: (name: string) => void): () => void {
  useReportRenamers.setState((s) => ({ renamers: { ...s.renamers, [id]: rename } }))
  return () =>
    useReportRenamers.setState((s) => {
      if (s.renamers[id] !== rename) return s
      const { [id]: _gone, ...rest } = s.renamers
      return { renamers: rest }
    })
}
