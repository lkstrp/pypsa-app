import { lazy, Suspense, useEffect } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Spinner } from "@/components/ui/spinner"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { RootLayout } from "@/shell"
import { NotFound } from "@/components/NotFound"
import { AuthProvider } from "@/stores/auth-provider"
import { LoginPage, RegisterPage, SetupPage, VerifyPage } from "@/features/auth"
import { recordRoute } from "@/lib/evidence"
import { queryClient } from "@/lib/api/query-client"

const ProjectsListPage = lazy(() => import("@/features/projects/ProjectsListPage"))
const WorkspaceShell = lazy(() => import("@/workspace/WorkspaceShell"))
const AssistantColumn = lazy(() => import("@/features/assistant/AssistantColumn"))
const NewProjectColumn = lazy(() => import("@/features/assistant/NewProjectColumn"))
const ProjectHome = lazy(() => import("@/features/projects/ProjectHome"))
const AdminPage = lazy(() => import("@/features/admin/AdminPage"))

/** The projects page beside the assistant column. */
function ProjectsWithColumn() {
  return (
    <div className="flex min-h-0 flex-1 flex-col bg-ground md:flex-row">
      <aside className="shrink-0 md:order-2 md:w-1/4 md:max-w-2/5 md:min-w-75">
        <Suspense fallback={<Spinner />}>
          <NewProjectColumn />
        </Suspense>
      </aside>
      <div className="min-h-0 min-w-0 flex-1 bg-editor md:order-1">
        <ProjectsListPage />
      </div>
    </div>
  )
}

/**
 * The route table, exported for tests — BrowserRouter is the app's own concern.
 * The boundary sits below App()'s Suspense, where a rejected lazy chunk import
 * surfaces, so a stale chunk after a deploy is caught too; keyed by pathname so
 * navigating away from a crashed route retries instead of pinning the surface.
 */
export function AppRoutes() {
  const { pathname } = useLocation()
  useEffect(() => recordRoute(pathname), [pathname])
  return (
    <QueryBoundary resetKey={pathname}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/verify" element={<VerifyPage />} />
        <Route path="/setup" element={<SetupPage />} />
        <Route element={<RootLayout />}>
          <Route index element={<Navigate to="/projects" replace />} />
          <Route path="projects" element={<ProjectsWithColumn />} />
          <Route
            path="projects/:projectId/*"
            element={
              <WorkspaceShell
                assistant={(projectId) => <AssistantColumn projectId={projectId} />}
                home={(projectId) => (
                  // Its own boundary, since suspending to the shell's would unmount the workspace's URL sync.
                  <Suspense fallback={null}>
                    <ProjectHome projectId={projectId} />
                  </Suspense>
                )}
              />
            }
          />
          <Route path="admin" element={<Navigate to="/admin/users" replace />} />
          <Route path="admin/:resource" element={<AdminPage />} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </QueryBoundary>
  )
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <TooltipProvider delay={300}>
          <BrowserRouter>
            <Suspense fallback={<Spinner />}>
              <AppRoutes />
            </Suspense>
          </BrowserRouter>
          <Toaster position="bottom-right" closeButton richColors duration={8000} />
        </TooltipProvider>
      </AuthProvider>
    </QueryClientProvider>
  )
}
