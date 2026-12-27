/** The report's inspector sections: outline, properties, linked networks and history. */
import type { Editor } from "@tiptap/core"
import { Network } from "lucide-react"
import { Button } from "@/components/ui/button"
import { PropertyList, PropertyRow } from "@/components/property-list"
import { DateTime } from "@/components/date-time"
import { ROLE_LABEL } from "@/lib/roles"
import { useDocument, useProject, useProjectContents } from "@/lib/api/queries"
import { openTab, useTabBridge } from "@/workspace"
import { DocumentHistory } from "@/features/documents"
import { canEdit } from "@/lib/roles"
import { Outline } from "./Outline"
import type { ReportDescriptor } from "./kind"

const MUTED = "text-xs text-muted-foreground"

export function OutlineSection({ onJump }: { onJump?: () => void }) {
  const [editor] = useTabBridge<Editor>("editor")
  return <Outline editor={editor} onJump={onJump} />
}

export function PropertiesSection({ desc }: { desc: ReportDescriptor }) {
  const { data: report } = useDocument(desc.projectId, desc.reportId)
  const { data: project } = useProject(desc.projectId)
  if (!report) return null
  return (
    <PropertyList>
      <PropertyRow label="Project">{project?.name ?? "…"}</PropertyRow>
      <PropertyRow label="Created">
        <DateTime value={report.created_at} />
      </PropertyRow>
      <PropertyRow label="Updated">
        <DateTime value={report.updated_at} />
      </PropertyRow>
      <PropertyRow label="Your role">{ROLE_LABEL[report.effective_role]}</PropertyRow>
    </PropertyList>
  )
}

export function HistorySection({ desc }: { desc: ReportDescriptor }) {
  const { data: report } = useDocument(desc.projectId, desc.reportId)
  const [flush] = useTabBridge<() => Promise<boolean>>("flush")
  if (!report) return null
  return (
    <DocumentHistory
      projectId={desc.projectId}
      documentId={desc.reportId}
      canRestore={canEdit(report.effective_role)}
      beforeRestore={flush}
    />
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
