import { Navigate } from "react-router"
import { GlobalPage } from "@/components/global-page"
import { useProjects } from "@/lib/api/queries"
import ProjectsListPage from "./ProjectsListPage"

/** The global projects page. With no projects at all (the query succeeded, unfiltered) it sends the user to start one. */
export default function ProjectsPage() {
  // The list below owns the error state, so a failed query must not throw past it.
  const { data, isPending, isFetching } = useProjects(undefined, { throwOnError: false })
  // A cached zero can be stale, say a project made since, so only a settled zero redirects.
  const empty = data?.meta.total === 0
  if (empty && !isFetching) return <Navigate to="/projects/new" replace />
  return (
    <GlobalPage width="projects">
      {/* Until the check answers, an empty list could flash before the redirect. */}
      <ProjectsListPage hold={isPending || empty} />
    </GlobalPage>
  )
}
