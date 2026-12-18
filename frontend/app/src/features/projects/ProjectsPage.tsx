import { Suspense, type ReactNode } from "react"
import { GlobalPage } from "@/components/global-page"
import { Spinner } from "@/components/ui/spinner"
import ProjectsListPage from "./ProjectsListPage"

/** The projects page beside the assistant column, which the route supplies (features do not import each other). */
export default function ProjectsPage({ column }: { column: ReactNode }) {
  return (
    <div className="flex min-h-0 flex-1 flex-col md:flex-row">
      <aside className="shrink-0 md:order-2 md:w-1/4 md:max-w-2/5 md:min-w-75">
        <Suspense fallback={<Spinner />}>{column}</Suspense>
      </aside>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col md:order-1">
        <GlobalPage width="projects">
          <ProjectsListPage />
        </GlobalPage>
      </div>
    </div>
  )
}
