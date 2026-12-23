/** The report tab's one section, `ReportEditor` filling the pane. */
import { useDescriptor } from "@/workspace"
import ReportEditor from "./ReportEditor"

export function DocumentSection({ entity: reportId }: { entity: string }) {
  const { projectId } = useDescriptor("report")
  return <ReportEditor projectId={projectId} reportId={reportId} />
}
