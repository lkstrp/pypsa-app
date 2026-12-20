import type { ReactNode } from "react"
import { Shield } from "lucide-react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { TableSkeleton } from "@/components/skeletons"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Skeleton } from "@/components/ui/skeleton"
import { ShellCardHeader, ShellCardPath, ShellCardTitle } from "@/components/ui/shell-card"
import { GlobalPage } from "@/components/global-page"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/lib/stores/auth"
import { useNavigate, useParams } from "react-router"
import { AdminActionSlot, AdminActionTarget } from "./action-slot"
import { UsersTab } from "./tabs/UsersTab"
import { ProjectsTab } from "./tabs/ProjectsTab"
import { RunsTab } from "./tabs/RunsTab"
import { BackendsTab } from "./tabs/BackendsTab"
import { SessionsTab } from "./tabs/SessionsTab"
import { InstanceSettings } from "@/features/instance-settings"
import { ModelsTab } from "./tabs/ModelsTab"
import { UsageTab } from "./tabs/UsageTab"

const RESOURCES = [
  "users",
  "projects",
  "runs",
  "backends",
  "sessions",
  "models",
  "settings",
  "usage",
] as const
type Resource = (typeof RESOURCES)[number]

/** Display label for a resource, on its pill and in the document title. */
const resourceLabel = (r: Resource): string => r[0].toUpperCase() + r.slice(1)

/** The section list, a vertical nav in the card body's left column. */
function AdminNav({
  resources,
  active,
  onPick,
}: {
  resources: readonly Resource[]
  active: Resource
  onPick: (r: Resource) => void
}) {
  return (
    <Tabs
      orientation="vertical"
      value={active}
      onValueChange={(v) => onPick(v as Resource)}
      className="shrink-0 p-2 max-md:max-h-40 max-md:overflow-y-auto md:w-55"
    >
      <TabsList variant="nav" aria-label="Resources">
        {resources.map((r) => (
          <TabsTrigger key={r} value={r}>
            {resourceLabel(r)}
          </TabsTrigger>
        ))}
      </TabsList>
    </Tabs>
  )
}

/** The Admin card: path and the section's action in the header, nav and content below. */
function AdminCard({
  resources,
  active,
  onPick,
  children,
}: {
  resources: readonly Resource[]
  active: Resource
  onPick: (r: Resource) => void
  children: ReactNode
}) {
  return (
    <AdminActionSlot>
      <GlobalPage
        width="admin"
        header={
          <ShellCardHeader className="pr-3.5" actions={<AdminActionTarget />}>
            <ShellCardPath segments={["Admin", resourceLabel(active)]} />
          </ShellCardHeader>
        }
        aside={<AdminNav resources={resources} active={active} onPick={onPick} />}
      >
        {children}
      </GlobalPage>
    </AdminActionSlot>
  )
}

export default function AdminPage() {
  const { resource = "users" } = useParams()
  const navigate = useNavigate()
  const { canAdminister, mode, instanceSettings } = useAuth()
  const resources = RESOURCES.filter((r) => r !== "settings" || instanceSettings === "admin_page")
  const active = (resources as readonly string[]).includes(resource)
    ? (resource as Resource)
    : "users"
  const cardProps = {
    resources,
    active,
    onPick: (r: Resource) => navigate(`/admin/${r}`),
  }

  // Nothing to name for someone who is being turned away. The shell's Admin
  // baseline stands over the access-denied state.
  useDocumentTitle(canAdminister ? `Admin · ${resourceLabel(active)}` : undefined)

  if (mode === "loading")
    return (
      <AdminCard {...cardProps}>
        <div className="mb-2 flex justify-end">
          <Skeleton className="h-7 w-55" />
        </div>
        <TableSkeleton rows={6} columns={6} />
      </AdminCard>
    )
  if (!canAdminister)
    return (
      <GlobalPage
        width="center"
        header={
          <ShellCardHeader>
            <ShellCardTitle>Admin</ShellCardTitle>
          </ShellCardHeader>
        }
      >
        <Empty className="border-0">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Shield />
            </EmptyMedia>
            <EmptyTitle>Access denied</EmptyTitle>
            <EmptyDescription>You do not have access to administration.</EmptyDescription>
          </EmptyHeader>
        </Empty>
      </GlobalPage>
    )

  return (
    <AdminCard {...cardProps}>
      <QueryBoundary resetKey={active}>
        {active === "users" && <UsersTab />}
        {active === "projects" && <ProjectsTab />}
        {active === "runs" && <RunsTab />}
        {active === "backends" && <BackendsTab />}
        {active === "sessions" && <SessionsTab />}
        {active === "models" && (
          <div className="pt-2">
            <ModelsTab />
          </div>
        )}
        {active === "settings" && (
          <div className="max-w-190 pt-2">
            <InstanceSettings />
          </div>
        )}
        {active === "usage" && <UsageTab />}
      </QueryBoundary>
    </AdminCard>
  )
}
