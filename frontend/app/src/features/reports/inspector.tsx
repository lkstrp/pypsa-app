/** The report's inspector sections: outline, properties and linked networks. */
import type { ReactNode } from "react"
import type { Editor } from "@tiptap/core"
import { Network } from "lucide-react"
import { Button } from "@/components/ui/button"
import { DateTime } from "@/components/date-time"
import { ROLE_LABEL } from "@/lib/roles"
import { useProject, useProjectContents, useReport } from "@/lib/api/queries"
import { openTab, useTabBridge } from "@/workspace"
import { Outline } from "./Outline"
import type { ReportDescriptor } from "./kind"

const MUTED = "text-xs text-muted-foreground"

export function OutlineSection() {
  const [editor] = useTabBridge<Editor>("editor")
  return <Outline editor={editor} />
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate">{children}</dd>
    </>
  )
}

export function PropertiesSection({ desc }: { desc: ReportDescriptor }) {
  const { data: report } = useReport(desc.reportId)
  const { data: project } = useProject(report?.project_id)
  if (!report) return null
  return (
    <dl data-slot="inspector-properties" className="text-xs">
      <Row label="Project">{project?.name ?? "…"}</Row>
      <Row label="Created">
        <DateTime value={report.created_at} />
      </Row>
      <Row label="Updated">
        <DateTime value={report.updated_at} />
      </Row>
      <Row label="Your role">{ROLE_LABEL[report.effective_role]}</Row>
    </dl>
  )
}

export function LinkedSection({ desc }: { desc: ReportDescriptor }) {
  const { data } = useProjectContents(desc.projectId)
  if (!data) return null
  const paths = data.reports.find((r) => r.id === desc.reportId)?.network_paths ?? []
  if (paths.length === 0) return <p className={MUTED}>Nothing linked</p>
  return (
    <ul className="flex flex-col gap-0.5">
      {paths.map((path) => (
        <li key={path}>
          <Button
            variant="ghost"
            size="xs"
            title={path}
            onClick={() => openTab({ kind: "network", path, projectId: desc.projectId })}
            className="w-full justify-start px-0"
          >
            <Network className="size-3.5 shrink-0 text-muted-foreground" />
            <span className="truncate">{path.split("/").pop()}</span>
          </Button>
        </li>
      ))}
    </ul>
  )
}
