/** The context graph definitions the console holds. */
import { useQuery } from "@tanstack/react-query"
import { api, unwrap } from "@/lib/api/client"
import { keys } from "./keys"

/** The stored versions, the most recently seen first. */
export function useGraphVersions() {
  return useQuery({
    queryKey: keys.graphVersions(),
    queryFn: async () => unwrap(await api.GET("/api/graph/definitions")),
  })
}

export function useGraphDefinition(hash: string | undefined) {
  return useQuery({
    queryKey: keys.graphDefinition(hash),
    enabled: hash !== undefined,
    queryFn: async () =>
      unwrap(await api.GET("/api/graph/definitions/{hash}", { params: { path: { hash: hash! } } })),
  })
}
