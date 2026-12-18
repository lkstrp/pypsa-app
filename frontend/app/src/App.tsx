import { lazy, Suspense, useEffect } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Spinner } from "@/components/ui/spinner"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { RootLayout } from "@/shell"
import { NotFound } from "@/components/NotFound"
import { AuthProvider } from "@/lib/stores/auth-provider"
import { LoginPage, RegisterPage, SetupPage, VerifyPage } from "@/features/auth"
import { recordRoute } from "@/lib/evidence"
import { queryClient } from "@/lib/api/query-client"

const ProjectsPage = lazy(() => import("@/features/projects/ProjectsPage"))
const WorkspaceShell = lazy(() => import("@/workspace/WorkspaceShell"))
const HomeSurface = lazy(() => import("@/features/home").then((m) => ({ default: m.HomeSurface })))
const AssistantColumn = lazy(() => import("@/features/assistant/AssistantColumn"))
const NewProjectColumn = lazy(() => import("@/features/assistant/NewProjectColumn"))
const AdminPage = lazy(() => import("@/features/admin/AdminPage"))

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
          <Route path="projects" element={<ProjectsPage column={<NewProjectColumn />} />} />
          <Route
            path="projects/:projectId/*"
            element={
              <WorkspaceShell
                assistant={(projectId) => <AssistantColumn projectId={projectId} />}
                home={(projectId) => <HomeSurface projectId={projectId} />}
              />
            }
          />
          <Route path="admin" element={<Navigate to="/admin/users" replace />} />
          <Route path="admin/:resource" element={<AdminPage />} />
          <Route path="*" element={<NotFound framed />} />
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
