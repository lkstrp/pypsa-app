import { CircleAlert } from "lucide-react"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { useOpenedNetwork } from "@/lib/api/queries"
import { KINDS, TabPage, useDescriptor } from "@/workspace"

/** The editor for a network. Workspace chrome (tabs, panels) lives in the editor group. */
export default function NetworkTab() {
  const desc = useDescriptor("network")
  const { path, projectId } = desc
  const { state, conversionError } = useOpenedNetwork(projectId, path)

  if (!path) return null

  if (state === "failed") {
    return (
      <Notice icon={<CircleAlert />} title="Conversion failed">
        {conversionError}
      </Notice>
    )
  }
  if (state && state !== "ready") {
    return <Notice icon={<Spinner delay={0} className="[&_svg]:size-3.5" />} title="Converting…" />
  }

  return <TabPage kind={KINDS.network} entity={desc} />
}

/** What stands in for the page of a network that has no record to draw. */
function Notice({
  icon,
  title,
  children,
}: {
  icon: React.ReactNode
  title: string
  children?: React.ReactNode
}) {
  return (
    <Empty role="status" className="flex-none border-0">
      <EmptyHeader>
        <EmptyMedia variant="icon">{icon}</EmptyMedia>
        <EmptyTitle>{title}</EmptyTitle>
        {children && <EmptyDescription>{children}</EmptyDescription>}
      </EmptyHeader>
    </Empty>
  )
}
