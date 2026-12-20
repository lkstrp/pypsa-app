/** The Review queue page, this week's sample of sessions to read and label. */
import { Header } from "@/components/shell/Header"
import { PageHeader } from "@/components/shell/PageHeader"
import { ErrorState, LoadingState } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { useReviewQueue } from "@/lib/api/queries"
import { weekStart } from "@/lib/format"
import { SessionTable } from "@/features/sessions/SessionTable"

export function ReviewPage() {
  const { data, isPending, isError, error, refetch } = useReviewQueue()

  const random = data?.items.filter((item) => item.picked_by === "random").length ?? 0
  const bySignal = data ? data.items.length - random : 0
  const percent = data && data.total > 0 ? Math.round((data.labelled / data.total) * 100) : 0

  return (
    <div className="flex h-full flex-col">
      <Header />
      <PageHeader title="Review queue" />
      <div className="flex-1 overflow-auto">
        {isError && !data ? (
          <ErrorState error={error} refetch={refetch} />
        ) : isPending ? (
          <LoadingState label="Loading review queue…" />
        ) : (
          <>
            <div className="flex flex-col gap-2 border-b border-border px-3 py-2">
              <p className="text-sm">
                Week of {weekStart(data.week)} · {data.total} sampled: {random} random, {bySignal} by signal ·{" "}
                {data.labelled} labelled
              </p>
              <div
                role="progressbar"
                aria-label="Labelled"
                aria-valuemin={0}
                aria-valuemax={data.total}
                aria-valuenow={data.labelled}
                className="h-1.5 w-full overflow-hidden rounded-full bg-muted"
              >
                <div className="h-full bg-primary" style={{ width: `${percent}%` }} />
              </div>
            </div>
            {data.items.length > 0 ? (
              <SessionTable
                rows={data.items.map((item) => item.row)}
                extra={{
                  header: "Label",
                  cell: (index) =>
                    data.items[index].labelled ? (
                      <Badge variant="success">labelled</Badge>
                    ) : (
                      <Badge variant="outline">open</Badge>
                    ),
                }}
              />
            ) : (
              <p className="p-4 text-sm text-muted-foreground">Nothing to review this week.</p>
            )}
          </>
        )}
      </div>
    </div>
  )
}
