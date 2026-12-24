import { FileCheck2 } from "lucide-react"
import { EmbedCard } from "@/components/embed-card"
import { Badge } from "@/components/ui/badge"
import { RailRow } from "@/components/ui/rail"
import type { BranchReportPart } from "@/lib/api/types"
import { humanize } from "@/lib/format"

/** A branch's report as the last row on its rail, unfolding to the summary and findings. */
export function BranchReport({ report }: { report: BranchReportPart }) {
  const { summary, dry_run_ok: dryRunOk, findings = [] } = report
  const empty = !summary && dryRunOk == null && findings.length === 0
  return (
    <RailRow
      icon={<FileCheck2 />}
      wraps
      object={
        <span className="line-clamp-2 whitespace-normal text-foreground">
          {summary || "Report"}
        </span>
      }
    >
      {empty ? null : (
        <EmbedCard className="w-full divide-y overflow-hidden">
          <div className="flex flex-wrap items-start gap-2.5 px-2.5 py-1.5 text-2xs">
            <span className="min-w-0 flex-1 font-medium">{summary}</span>
            {dryRunOk != null && (
              <Badge size="sm" variant={dryRunOk ? "success" : "destructive"}>
                {dryRunOk ? "Dry run passed" : "Dry run failed"}
              </Badge>
            )}
          </div>
          {findings.map((finding, i) => (
            <div key={i} className="flex flex-col gap-0.5 px-2.5 py-1.5 text-2xs">
              <div className="flex items-center gap-2">
                <Badge
                  size="sm"
                  variant={finding.severity === "blocking" ? "destructive" : "muted"}
                >
                  {humanize(finding.severity)}
                </Badge>
                <span className="min-w-0 flex-1 truncate font-mono font-medium">
                  {finding.target}
                </span>
              </div>
              <p>{finding.problem}</p>
              <p className="font-mono text-muted-foreground">{finding.evidence}</p>
              {finding.fix && (
                <p className="text-muted-foreground">
                  Fix: set <span className="font-mono">{finding.fix.key}</span> in{" "}
                  <span className="font-mono">{finding.fix.file}</span> to{" "}
                  <span className="font-mono">{finding.fix.new_value}</span> ({finding.fix.why})
                </p>
              )}
            </div>
          ))}
        </EmbedCard>
      )}
    </RailRow>
  )
}
