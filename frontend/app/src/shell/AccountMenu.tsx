/** The avatar's menu. */
import {
  CircleUser,
  LogOut,
  MessageSquare,
  Monitor,
  Moon,
  SunMoon,
  Settings,
  Shield,
  Sun,
  Wallet,
} from "lucide-react"
import { useLocation, useNavigate } from "react-router"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useLogout } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { isSettingsPath, settingsPath } from "@/lib/settings-sections"
import { showDialog } from "@/lib/stores/dialogs"
import { useThemeStore, type Theme } from "@/lib/theme"
import { useAuth } from "@/lib/stores/auth"
import { useBalanceCue } from "./use-balance-cue"

const THEMES = [
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
  { value: "system", label: "System", icon: Monitor },
] as const

/** Admin, the theme switch and Sign out, in the account menu. */
function AccountMenuItems() {
  const { canAdminister, user } = useAuth()
  const { theme, setTheme } = useThemeStore()
  const navigate = useNavigate()
  const logout = useLogout()
  return (
    <>
      {canAdminister && (
        <div className="px-1 pt-1">
          <DropdownMenuItem tier="panel" onClick={() => navigate("/admin")}>
            <Shield className="size-4" />
            Admin
          </DropdownMenuItem>
        </div>
      )}
      <div className="flex items-center justify-between gap-2.5 px-3.5 py-2 text-sm max-md:py-0">
        <span className="flex items-center gap-2.5">
          <SunMoon className="size-4 text-muted-foreground" />
          Theme
        </span>
        <ToggleGroup
          aria-label="Theme"
          variant="segmented"
          size="xs"
          spacing={0}
          value={[theme]}
          onValueChange={(v) => v[0] && setTheme(v[0] as Theme)}
        >
          {THEMES.map(({ value, label, icon: Icon }) => (
            <ToggleGroupItem
              key={value}
              value={value}
              aria-label={label}
              className="max-md:size-11"
            >
              <Icon className="size-3.5" />
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
      </div>
      {user && (
        <>
          <DropdownMenuSeparator className="my-0" />
          <div className="px-1 pt-1 pb-1.5">
            <DropdownMenuItem tier="panel" onClick={() => logout.mutate()}>
              <LogOut className="size-4" />
              Sign out
            </DropdownMenuItem>
          </div>
        </>
      )}
    </>
  )
}

export function AccountMenu({
  side = "right",
  onGround = false,
}: {
  /** Where the menu and tooltip open. */
  side?: "right" | "bottom"
  /** The rail lies on the ground, not on a card. */
  onGround?: boolean
}) {
  const navigate = useNavigate()
  const replace = isSettingsPath(useLocation().pathname)
  const { mode, user, feedbackEnabled } = useAuth()
  const balance = useBalanceCue()
  // Local mode is "authenticated" with no user: the menu still holds Settings and feedback.
  if (mode !== "authenticated") return null

  const initials = user?.username.slice(0, 2).toUpperCase()
  // A warning balance is named in words too, not only by the dot's colour.
  const warning = balance?.alert ? balance.label : null
  const trigger = (
    <Button
      variant="rail"
      aria-label={warning ? `Account, ${warning}` : "Account"}
      className="relative"
    />
  )
  return (
    <DropdownMenu>
      <Tooltip>
        <TooltipTrigger render={<DropdownMenuTrigger render={trigger} />}>
          {user ? (
            <Avatar size="dock">
              <AvatarImage src={user.avatar_url ?? undefined} />
              <AvatarFallback>{initials}</AvatarFallback>
            </Avatar>
          ) : (
            <CircleUser />
          )}
          {/* The menu's balance row is out of sight, so a warning tone also marks the avatar. */}
          {balance?.alert && (
            <span
              data-slot="balance-dot"
              aria-hidden
              className={cn(
                // The rail's button is wider than its avatar, so the dot moves in to meet it.
                "absolute top-1 right-1 size-2 rounded-full bg-current ring-2 max-md:top-2 max-md:right-2",
                onGround ? "ring-ground" : "ring-card",
                balance.tone,
              )}
            />
          )}
        </TooltipTrigger>
        <TooltipContent side={side}>
          {[user?.username ?? "Account", warning].filter(Boolean).join(" · ")}
        </TooltipContent>
      </Tooltip>
      <DropdownMenuContent variant="panel" side={side} align="end" className="w-59">
        {user && (
          <>
            <div className="flex items-center gap-2.5 px-3 py-2.5">
              <Avatar size="dock">
                <AvatarImage src={user.avatar_url ?? undefined} />
                <AvatarFallback>{initials}</AvatarFallback>
              </Avatar>
              <div className="grid min-w-0 text-left leading-tight">
                <span className="truncate font-semibold">{user.username}</span>
                <span className="truncate text-xs text-muted-foreground">{user.email}</span>
              </div>
            </div>
            <DropdownMenuSeparator className="my-0" />
          </>
        )}
        <div className="px-1 py-1">
          <DropdownMenuItem tier="panel" onClick={() => navigate(settingsPath(), { replace })}>
            <Settings className="size-4" />
            Settings
          </DropdownMenuItem>
          {balance && (
            <DropdownMenuItem
              tier="panel"
              onClick={() => navigate(settingsPath("usage"), { replace })}
            >
              <Wallet className={cn("size-4", balance.tone)} />
              {balance.label}
            </DropdownMenuItem>
          )}
          {feedbackEnabled && (
            <DropdownMenuItem tier="panel" onClick={() => showDialog({ kind: "feedback" })}>
              <MessageSquare className="size-4" />
              Send feedback
            </DropdownMenuItem>
          )}
        </div>
        <DropdownMenuSeparator className="my-0" />
        <AccountMenuItems />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
