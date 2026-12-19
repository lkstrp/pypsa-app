/** The avatar's menu. */
import {
  CircleUser,
  LogOut,
  MessageSquare,
  Monitor,
  Moon,
  Settings,
  Shield,
  Sun,
  Wallet,
} from "lucide-react"
import { useNavigate } from "react-router"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Item } from "@/components/ui/item"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useLogout } from "@/lib/api/queries"
import { cn } from "@/lib/utils"
import { openSettings, showDialog } from "@/lib/stores/dialogs"
import { useThemeStore, type Theme } from "@/lib/theme"
import { useAuth } from "@/lib/stores/auth"
import { useBalanceCue } from "./use-balance-cue"

const THEMES = [
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
  { value: "system", label: "System", icon: Monitor },
] as const

// A dropdown zeroes an Item's padding, so the rows restate the menu's 12px inset.
const ROW = (
  <Item
    variant="row"
    size="xs"
    className="in-data-[slot=dropdown-menu-content]:px-3 in-data-[slot=dropdown-menu-content]:py-1.25"
  />
)

/** Admin, the theme switch and Sign out, in the account menu. */
function AccountMenuItems() {
  const { canAdminister, user } = useAuth()
  const { theme, setTheme } = useThemeStore()
  const navigate = useNavigate()
  const logout = useLogout()
  return (
    <>
      {canAdminister && (
        <div className="pt-1">
          <DropdownMenuItem render={ROW} onClick={() => navigate("/admin")}>
            <Shield className="size-4" />
            Admin
          </DropdownMenuItem>
        </div>
      )}
      <div className="flex items-center justify-between px-3 py-2 text-sm">
        <span>Theme</span>
        <ToggleGroup
          aria-label="Theme"
          variant="segmented"
          size="xs"
          spacing={0}
          value={[theme]}
          onValueChange={(v) => v[0] && setTheme(v[0] as Theme)}
        >
          {THEMES.map(({ value, label, icon: Icon }) => (
            <ToggleGroupItem key={value} value={value} aria-label={label}>
              <Icon className="size-3.5" />
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
      </div>
      {user && (
        <>
          <DropdownMenuSeparator className="my-0" />
          <div className="pt-1 pb-1.5">
            <DropdownMenuItem render={ROW} onClick={() => logout.mutate()}>
              <LogOut className="size-4" />
              Sign out
            </DropdownMenuItem>
          </div>
        </>
      )}
    </>
  )
}

export function AccountMenu() {
  const { mode, user, feedbackEnabled } = useAuth()
  const balance = useBalanceCue()
  // Local mode is "authenticated" with no user: the menu still holds Settings and feedback.
  if (mode !== "authenticated") return null

  const initials = user?.username.slice(0, 2).toUpperCase()
  // A warning balance is named in words too, not only by the dot's colour.
  const warning = balance?.alert ? balance.label : null
  const trigger = (
    <Button
      variant="dock"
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
            <CircleUser className="size-4" />
          )}
          {/* The menu's balance row is out of sight, so a warning tone also marks the avatar. */}
          {balance?.alert && (
            <span
              data-slot="balance-dot"
              aria-hidden
              className={cn(
                "absolute -top-0.5 -right-0.5 size-2 rounded-full bg-current ring-2 ring-ground",
                balance.tone,
              )}
            />
          )}
        </TooltipTrigger>
        <TooltipContent side="bottom">
          {[user?.username ?? "Account", warning].filter(Boolean).join(" · ")}
        </TooltipContent>
      </Tooltip>
      <DropdownMenuContent variant="pop" side="bottom" align="end" className="w-59">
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
        <div className="pt-1 pb-1">
          <DropdownMenuItem render={ROW} onClick={() => openSettings()}>
            <Settings className="size-4" />
            Settings
          </DropdownMenuItem>
          {balance && (
            <DropdownMenuItem render={ROW} onClick={() => openSettings("usage")}>
              <Wallet className={cn("size-4", balance.tone)} />
              {balance.label}
            </DropdownMenuItem>
          )}
          {feedbackEnabled && (
            <DropdownMenuItem render={ROW} onClick={() => showDialog({ kind: "feedback" })}>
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
