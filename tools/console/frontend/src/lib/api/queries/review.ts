/** The weekly review sample. */
import { useQuery } from "@tanstack/react-query"
import { api, unwrap } from "@/lib/api/client"
import { keys } from "./keys"

/** This week's review sample, for the Sessions sub-nav's progress. */
export function useReviewQueue() {
  return useQuery({
    queryKey: keys.reviewQueue(),
    queryFn: async () => unwrap(await api.GET("/api/review")),
  })
}
