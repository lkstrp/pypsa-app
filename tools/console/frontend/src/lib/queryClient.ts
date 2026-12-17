import { QueryClient } from "@tanstack/react-query"
import { ApiError } from "@/lib/api/client"

/** One retry for a network or server failure, none for a 4xx, so an error state shows promptly. */
export function shouldRetry(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false
  return failureCount < 1
}

export function createQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: shouldRetry, retryDelay: 500 } } })
}
