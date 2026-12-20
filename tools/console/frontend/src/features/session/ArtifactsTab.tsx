/** The session page's Artifacts tab, the session's bundle YAML as mono text. */
import { ErrorState } from "@/components/states"
import { useArtifacts } from "@/lib/api/queries"

interface ArtifactsTabProps {
  sessionId: string
}

export function ArtifactsTab({ sessionId }: ArtifactsTabProps) {
  const { data, error, refetch } = useArtifacts(sessionId)

  if (error && !data) return <ErrorState error={error} refetch={refetch} />

  if (!data) {
    return <p className="p-4 text-sm text-muted-foreground">Loading artifacts…</p>
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-1.5 overflow-auto p-4">
      <span className="text-sm font-medium">bundle.yaml</span>
      <pre className="font-mono text-xs whitespace-pre-wrap">{data.bundle ?? "not written yet"}</pre>
    </div>
  )
}
