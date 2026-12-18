import { Shield } from "lucide-react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { TableSkeleton } from "@/components/skeletons"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Skeleton } from "@/components/ui/skeleton"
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

/** The nav row: the section pills on the left, the active section's action on the right. */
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
    <div className="flex h-11 shrink-0 items-center px-1.5">
      {/* The scroller clips on both axes, so its padding leaves room for the pills' focus ring. */}
      <div className="mx-auto -my-1 flex w-full max-w-285 items-center gap-0.75 overflow-x-auto px-1 py-1">
        <Tabs value={active} onValueChange={(v) => onPick(v as Resource)}>
          <TabsList variant="pill" aria-label="Resources" className="gap-0.75">
            {resources.map((r) => (
              <TabsTrigger key={r} value={r}>
                {resourceLabel(r)}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <AdminActionTarget />
      </div>
    </div>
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
  const nav = (
    <AdminNav resources={resources} active={active} onPick={(r) => navigate(`/admin/${r}`)} />
  )

  // Nothing to name for someone who is being turned away. The shell's Admin
  // baseline stands over the access-denied state.
  useDocumentTitle(canAdminister ? `Admin · ${resourceLabel(active)}` : undefined)

  if (mode === "loading")
    return (
      <AdminActionSlot>
        <GlobalPage width="admin" header={nav}>
          <div className="mb-2 flex justify-end">
            <Skeleton className="h-7 w-55" />
          </div>
          <TableSkeleton rows={6} columns={6} />
        </GlobalPage>
      </AdminActionSlot>
    )
  if (!canAdminister)
    return (
      <GlobalPage width="center">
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
    <AdminActionSlot>
      <GlobalPage width="admin" header={nav}>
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
      </GlobalPage>
    </AdminActionSlot>
  )
}
