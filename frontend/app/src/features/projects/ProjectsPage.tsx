import { GlobalPage } from "@/components/global-page"
import { ShellCardHeader, ShellCardTitle } from "@/components/ui/shell-card"
import ProjectsListPage from "./ProjectsListPage"

/** The global projects page. */
export default function ProjectsPage() {
  return (
    <GlobalPage
      width="full"
      header={
        <ShellCardHeader>
          <ShellCardTitle>Projects</ShellCardTitle>
        </ShellCardHeader>
      }
    >
      <ProjectsListPage />
    </GlobalPage>
  )
}
