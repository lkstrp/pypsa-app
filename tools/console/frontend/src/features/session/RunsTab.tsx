/** The session page's Runs tab, a table of the runs the session's turns started. */
import { ErrorState } from "@/components/states"
import { useRuns } from "@/lib/api/queries"

interface RunsTabProps {
  sessionId: string
  onSelectTurn: (index: number) => void
}

export function RunsTab({ sessionId, onSelectTurn }: RunsTabProps) {
  const { data: runs, error, refetch } = useRuns(sessionId)

  if (error && !runs) return <ErrorState error={error} refetch={refetch} />
  if (!runs) return <p className="p-4 text-sm text-muted-foreground">Loading runs…</p>

  return (
    <div className="flex h-full min-h-0 flex-col gap-4 overflow-auto p-4">
      {runs.length === 0 ? (
        <p className="text-sm text-muted-foreground">No runs yet.</p>
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-xs text-muted-foreground">
              <th className="pb-2 font-medium">Name</th>
              <th className="pb-2 font-medium">Run</th>
              <th className="pb-2 font-medium">Turn</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr key={run.run_id} className="border-b border-border">
                <td className="py-1.5">{run.name ?? run.run_id}</td>
                <td className="py-1.5 font-mono text-xs text-muted-foreground">{run.run_id}</td>
                <td className="py-1.5">
                  <button
                    type="button"
                    onClick={() => onSelectTurn(run.turn_index)}
                    className="text-sm underline underline-offset-2 hover:text-foreground"
                  >
                    view turn {run.turn_index + 1}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}
