/** The Inbox pages' queries and mutations. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap } from "@/lib/api/client"
import { keys, type InboxFilters } from "./keys"

export function useInbox(filters: InboxFilters = {}) {
  return useQuery({
    queryKey: keys.inbox(filters),
    queryFn: async () => unwrap(await api.GET("/api/inbox", { params: { query: filters } })),
  })
}

export function useReport(id: string) {
  return useQuery({
    queryKey: keys.inboxReport(id),
    queryFn: async () => unwrap(await api.GET("/api/inbox/{feedback_id}", { params: { path: { feedback_id: id } } })),
  })
}

/** Marks a report seen or unseen. Opening a report never calls this. */
export function useSetSeen(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (seen: boolean) =>
      unwrap(await api.PATCH("/api/inbox/{feedback_id}", { params: { path: { feedback_id: id } }, body: { seen } })),
    onSuccess: (data) => {
      qc.setQueryData(keys.inboxReport(id), data)
      qc.invalidateQueries({ queryKey: keys.inbox() })
    },
  })
}

export function useDeleteReport() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) => {
      // 204 has no body, which `unwrap` treats as broken, so check the status here.
      const result = await api.DELETE("/api/inbox/{feedback_id}", { params: { path: { feedback_id: id } } })
      if (!result.response.ok) unwrap({ error: result.error, response: result.response })
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.inbox() }),
  })
}
