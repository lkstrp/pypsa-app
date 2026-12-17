import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { BrowserRouter, Route, Routes } from "react-router"
import { BatchPage } from "@/features/batches"
import { InboxDetailPage, InboxPage } from "@/features/inbox"
import { SessionPage } from "@/features/session"
import { SessionsPage } from "@/features/sessions"
import { SchedulesPage } from "@/features/schedules"

/** The route table, exported for tests. */
export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<SessionsPage />} />
      <Route path="/sessions/:sessionId" element={<SessionPage />} />
      <Route path="/inbox" element={<InboxPage />} />
      <Route path="/inbox/:id" element={<InboxDetailPage />} />
      <Route path="/batches/:batch" element={<BatchPage />} />
      <Route path="/schedules" element={<SchedulesPage />} />
    </Routes>
  )
}

const queryClient = new QueryClient()

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  )
}
