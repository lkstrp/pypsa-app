/**
 * The session gate. Mode is driven by /version's auth capabilities first,
 * then /auth/me. An explicit auth.enabled:false is authenticated with no
 * user, setup pending funnels to /setup, and otherwise /auth/me answers 200
 * (authenticated) or 401 (anonymous). Anything else is `error` rather than a
 * splash that spins forever. The document is bound to the user it loaded for
 * (`lib/user-storage.ts`) and reloads once the session belongs to anyone else,
 * also when another tab signs them out or someone else in.
 * A page restored from the back-forward cache always reloads, since it cannot
 * know whether its user has signed out meanwhile. When an unsaved edit lets the user cancel the
 * reload, a notice covers the page until /auth/me confirms the bound user. A local app opened
 * without its link gets only the message saying so.
 */
import { RotateCw, Unlink } from "lucide-react"
import { useEffect, useLayoutEffect, useState, type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { ShellCard } from "@/components/ui/shell-card"
import { ApiError, LOCAL_TOKEN_REQUIRED } from "@/lib/api/errors"
import { useMe, useVersion } from "@/lib/api/queries"
import { AuthContext, capabilities, type AuthMode, type AuthState } from "@/lib/stores/auth"
import {
  bindUser,
  LOCAL_USER,
  onUserChangedElsewhere,
  setUserLeft,
  useBoundUser,
} from "@/lib/user-storage"

interface NoticeProps {
  icon: ReactNode
  title: string
  description: string
  action?: ReactNode
}

function Notice({ icon, title, description, action }: NoticeProps) {
  return (
    <div className="flex h-full p-(--stage-gap)">
      <ShellCard className="flex-1">
        <Empty className="border-0">
          <EmptyHeader>
            <EmptyMedia variant="icon">{icon}</EmptyMedia>
            <EmptyTitle>{title}</EmptyTitle>
            <EmptyDescription>{description}</EmptyDescription>
          </EmptyHeader>
          {action && <EmptyContent>{action}</EmptyContent>}
        </Empty>
      </ShellCard>
    </div>
  )
}

/** Hides the page and reloads it, calling `onStay` when an unsaved edit lets the user cancel that. */
function leave(onStay: () => void) {
  setUserLeft(true)
  // The page stays painted until the reload commits.
  document.documentElement.hidden = true
  // Added last, so it runs after the editors' own listeners.
  window.addEventListener(
    "beforeunload",
    (e) => {
      if (e.defaultPrevented) onStay()
    },
    { once: true },
  )
  window.location.reload()
}

export function AuthProvider({ children }: { children: ReactNode }) {
  // The user cancelled the reload, so a notice covers the page until its user is confirmed.
  const [stayed, setStayed] = useState(false)
  useEffect(() => {
    if (stayed) return
    const onLeave = () => leave(() => setStayed(true))
    const onPageShow = (e: PageTransitionEvent) => {
      if (e.persisted) onLeave()
    }
    window.addEventListener("pageshow", onPageShow)
    const unsubscribe = onUserChangedElsewhere(onLeave)
    return () => {
      window.removeEventListener("pageshow", onPageShow)
      unsubscribe()
    }
  }, [stayed])
  useLayoutEffect(() => {
    // Only now is the notice in place of the page.
    if (stayed) document.documentElement.hidden = false
  }, [stayed])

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
  const sharing = { instanceVisible: version?.sharing?.instance_visible ?? false }

  // Wait for /version so a deployment without auth never probes /auth/me (a 404).
  const {
    data: me,
    isError: meError,
    refetch: refetchMe,
  } = useMe({
    enabled: !!version && !authDisabled && !setupRequired,
    throwOnError: false,
  })

  // Null is nobody, undefined is not known yet.
  let userKey: string | null | undefined
  if (!version) userKey = undefined
  else if (authDisabled) userKey = LOCAL_USER
  else if (setupRequired) userKey = null
  else userKey = me === undefined ? undefined : (me?.id ?? null)

  const boundUser = useBoundUser()
  useLayoutEffect(() => {
    if (stayed || userKey === undefined || userKey === boundUser) return
    if (boundUser !== null) leave(() => setStayed(true))
    else if (userKey !== null) bindUser(userKey)
  }, [userKey, boundUser, stayed])

  let mode: AuthMode
  if (versionError && !version) mode = "error"
  else if (!version) mode = "loading"
  // The bind or the reload is pending, and no user's page may show under another's session.
  else if (userKey !== undefined && userKey !== boundUser) mode = "loading"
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
    sharing,
    ...capabilities(mode, user, modelManagement),
  }

  if (versionFailure instanceof ApiError && versionFailure.code === LOCAL_TOKEN_REQUIRED) {
    return (
      <Notice
        icon={<Unlink />}
        title="This app was opened without its link."
        description="Open the link that pypsa-app printed in the terminal."
      />
    )
  }

  if (stayed) {
    const showOrReload = async () => {
      if (!authDisabled) {
        const { isSuccess, data } = await refetchMe()
        if (!isSuccess || data?.id !== boundUser) return window.location.reload()
      }
      setUserLeft(false)
      setStayed(false)
    }
    return (
      <Notice
        icon={<RotateCw />}
        title="You may have been signed out"
        description="To keep edits, sign in from another tab."
        action={
          <Button variant="outline" onClick={() => void showOrReload()}>
            Reload
          </Button>
        }
      />
    )
  }

  return <AuthContext value={value}>{children}</AuthContext>
}
