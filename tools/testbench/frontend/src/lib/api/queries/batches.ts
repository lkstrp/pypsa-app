/** The batch page's query. */
import { useQuery } from "@tanstack/react-query"
import { api, unwrap } from "@/lib/api/client"
import { keys } from "./keys"

/** A batch's branch trees, one per persona and trial. */
export function useBatchBranches(batch: string) {
  return useQuery({
    queryKey: keys.batchBranches(batch),
    queryFn: async () =>
      unwrap(await api.GET("/api/batches/{batch}/branches", { params: { path: { batch } } })),
  })
}
