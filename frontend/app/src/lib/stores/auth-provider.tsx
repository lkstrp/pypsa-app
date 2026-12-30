/**
 * The session gate. Mode is driven by /version's auth capabilities first,
 * then /auth/me. An explicit auth.enabled:false is authenticated with no
 * user, setup pending funnels to /setup, and otherwise /auth/me answers 200
 * (authenticated) or 401 (anonymous). Anything else is `error` rather than a
 * splash that spins forever. A page restored from the back-forward cache
 * re-reads /auth/me, so Back after logout lands on login rather than the
 * cached signed-in page. A local app opened without its link gets only the
 * message saying so.
 */
import { useQueryClient } from "@tanstack/react-query"
import { Unlink } from "lucide-react"
import { useEffect, type ReactNode } from "react"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { ShellCard } from "@/components/ui/shell-card"
import { ApiError, LOCAL_TOKEN_REQUIRED } from "@/lib/api/errors"
import { authKeys, useMe, useVersion } from "@/lib/api/queries"
import { AuthContext, capabilities, type AuthMode, type AuthState } from "@/lib/stores/auth"

function OpenedWithoutLink() {
  return (
    <div className="flex h-full p-(--stage-gap)">
      <ShellCard className="flex-1">
        <Empty className="border-0">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Unlink />
            </EmptyMedia>
            <EmptyTitle>This app was opened without its link.</EmptyTitle>
            <EmptyDescription>
              Open the link that pypsa-app printed in the terminal.
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      </ShellCard>
    </div>
  )
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  useEffect(() => {
    const onPageShow = (e: PageTransitionEvent) => {
      if (e.persisted) void queryClient.invalidateQueries({ queryKey: authKeys.me() })
    }
    window.addEventListener("pageshow", onPageShow)
    return () => window.removeEventListener("pageshow", onPageShow)
  }, [queryClient])

  const {
    data: version,
    error: versionFailure,
    isError: versionError,
  } = useVersion({ throwOnError: false })
  // Only an explicit enabled:false means auth is off, so stubs without the block still consult /auth/me.
  const auth = version?.auth
  const authDisabled = auth?.enabled === false
  const setupRequired = auth?.enabled === true && auth.setup_required
  const registrationEnabled = auth?.registration_enabled ?? false
  const passwordLoginEnabled = auth?.password_login_enabled ?? true
  const oidcEnabled = auth?.oidc_enabled ?? false
  const oidcProviderName = auth?.oidc_provider_name ?? null
  const sharing = {
    instanceVisible: version?.sharing?.instance_visible ?? false,
    memberLookup: version?.sharing?.member_lookup ?? false,
  }

  // Wait for /version so a deployment without auth never probes /auth/me (a 404).
  const { data: me, isError: meError } = useMe({
    enabled: !!version && !authDisabled && !setupRequired,
    throwOnError: false,
  })

  let mode: AuthMode
  if (versionError && !version) mode = "error"
  else if (!version) mode = "loading"
  else if (authDisabled) mode = "authenticated"
  else if (setupRequired) mode = "anonymous" // routing funnels this to /setup
  else if (meError && me === undefined) mode = "error"
  else if (me === undefined) mode = "loading"
  else mode = me === null ? "anonymous" : "authenticated"

  const user = me ?? null
  const modelManagement = version?.model_management ?? null
  const value: AuthState = {
    mode,
    authEnabled: auth?.enabled === true,
    localFiles: version?.local_files ?? false,
    feedbackEnabled: version?.feedback_enabled ?? false,
    feedbackTranscript: version?.mode === "local",
    modelManagement,
    instanceSettings: version?.instance_settings ?? null,
    pixiAvailable: version?.pixi_available ?? true,
    user,
    version: version ?? null,
    runsEnabled: version?.runs_enabled ?? false,
    execEnabled: version?.exec_enabled ?? false,
    agent: version?.agent ?? "unconfigured",
    setupRequired,
    registrationEnabled,
    passwordLoginEnabled,
    oidcEnabled,
    oidcProviderName,
    sharing,
    ...capabilities(mode, user, modelManagement),
  }

  if (versionFailure instanceof ApiError && versionFailure.code === LOCAL_TOKEN_REQUIRED) {
    return <OpenedWithoutLink />
  }

  return <AuthContext value={value}>{children}</AuthContext>
}
