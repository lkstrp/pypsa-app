import { QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Route, Routes } from "react-router"
import { NotFound } from "@/components/states"
import { BatchesPage, BatchPage, CasePanel, SchedulesPage } from "@/features/evals"
import { GraphPage } from "@/features/graph"
import { InboxPage, ReportPage } from "@/features/inbox"
import { OverviewPage } from "@/features/overview"
import { ReviewPage } from "@/features/review"
import { SessionPage } from "@/features/session"
import { SessionsPage } from "@/features/sessions"
import { SettingsPage } from "@/features/settings"
import { createQueryClient } from "@/lib/queryClient"

/** The route table, exported for tests. */
export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<OverviewPage />} />
      <Route path="/evals/batches" element={<BatchesPage />} />
      <Route path="/evals/batches/:batch" element={<BatchPage />}>
        <Route path="cases/:caseKey" element={<CasePanel />} />
      </Route>
      <Route path="/evals/schedules" element={<SchedulesPage />} />
      <Route path="/sessions" element={<SessionsPage />} />
      <Route path="/sessions/review" element={<ReviewPage />} />
      <Route path="/sessions/:sessionId" element={<SessionPage />} />
      <Route path="/graph" element={<GraphPage />} />
      <Route path="/inbox" element={<InboxPage />} />
      <Route path="/inbox/:id" element={<ReportPage />} />
      <Route path="/settings" element={<SettingsPage />} />
      <Route path="*" element={<NotFound />} />
    </Routes>
  )
}

const queryClient = createQueryClient()

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  )
}
