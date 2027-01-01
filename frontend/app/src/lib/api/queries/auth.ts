/**
 * The app version, the signed-in user, and the auth flows: login, register,
 * setup, logout, the password change and the reset of a forgotten password.
 */
import { queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { announceSignOut } from "@/lib/user-storage"
import { api, unwrap, unwrapVoid } from "../client"
import type {
  ForgotPasswordRequest,
  LoginRequest,
  RedeemResetRequest,
  RegisterRequest,
  SetupRequest,
  UserResponse,
  VerifyRequest,
} from "../types"
import { showApiError, type ReadOptions } from "./shared"

export const authKeys = {
  version: () => ["auth", "version"],
  me: () => ["auth", "me"],
}

const versionQuery = () =>
  queryOptions({
    queryKey: authKeys.version(),
    queryFn: async () => unwrap(await api.GET("/api/v1/version/")),
    staleTime: Infinity,
  })

export function useVersion(opts?: ReadOptions) {
  return useQuery({ ...versionQuery(), ...opts })
}

/**
 * The signed-in user, or null when there is none. /auth/me answers 200, 401
 * (signed out) or 403 (the account is no longer active); both refusals mean no
 * session, so this is the one read that looks at a status.
 */
const meQuery = () =>
  queryOptions({
    queryKey: authKeys.me(),
    queryFn: async ({ signal }): Promise<UserResponse | null> => {
      const res = await api.GET("/api/v1/auth/me", { signal })
      if (res.response.status === 401 || res.response.status === 403) return null
      return unwrap(res)
    },
    staleTime: 5 * 60_000,
    retry: false,
  })

export function useMe(opts?: ReadOptions) {
  return useQuery({ ...meQuery(), ...opts })
}

/**
 * POST the logout (204 either way), then drop the loaded data, here and in the browser's other
 * tabs, and land on the login screen, in place of the page that signed out so that Back does not
 * return to it.
 */
export function useLogout() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => unwrapVoid(await api.POST("/api/v1/auth/logout")),
    onSettled: () => {
      qc.clear()
      announceSignOut()
      window.location.replace("/login")
    },
  })
}

/** A signed-in user changing their own password. 403 on a wrong current password. */
export function useChangePassword() {
  return useMutation({
    mutationFn: async (body: { current_password: string; new_password: string }) =>
      unwrapVoid(await api.PUT("/api/v1/auth/password", { body })),
    onError: showApiError,
  })
}

/**
 * The signed-out auth pages render their own inline error and
 * handle success themselves, so these hooks add no toast and no `onError`,
 * just `mutateAsync` to await and `isPending` to disable the submit button.
 */
export function useLogin() {
  return useMutation({
    mutationFn: async (body: LoginRequest) =>
      unwrap(await api.POST("/api/v1/auth/login", { body })),
  })
}

export function useRegister() {
  return useMutation({
    mutationFn: async (body: RegisterRequest) =>
      unwrap(await api.POST("/api/v1/auth/register", { body })),
  })
}

/** Finish a sign-up with the token from the link, signing in an active account. */
export function useVerifySignup() {
  return useMutation({
    mutationFn: async (body: VerifyRequest) =>
      unwrap(await api.POST("/api/v1/auth/verify", { body })),
  })
}

/** Ask for a mailed link. 204 whether or not the address has an account. */
export function useForgotPassword() {
  return useMutation({
    mutationFn: async (body: ForgotPasswordRequest) =>
      unwrapVoid(await api.POST("/api/v1/auth/forgot-password", { body })),
  })
}

/** Set a new password with the token from the link, which signs nobody in. */
export function useRedeemReset() {
  return useMutation({
    mutationFn: async (body: RedeemResetRequest) =>
      unwrapVoid(await api.POST("/api/v1/auth/reset-password", { body })),
  })
}

export function useSetup() {
  return useMutation({
    mutationFn: async (body: SetupRequest) =>
      unwrap(await api.POST("/api/v1/auth/setup", { body })),
  })
}
