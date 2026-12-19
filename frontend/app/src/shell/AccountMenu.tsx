/** The avatar's menu. */
import { LogOut, Monitor, Moon, Shield, Sun } from "lucide-react"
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
import { useThemeStore, type Theme } from "@/lib/theme"
import { useAuth } from "@/lib/stores/auth"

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

/** The theme switch, Admin and Sign out, shared by the avatar and mobile menus. */
export function AccountMenuItems() {
  const { canAdminister, user } = useAuth()
  const { theme, setTheme } = useThemeStore()
  const navigate = useNavigate()
  const logout = useLogout()
  return (
    <>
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
      {(canAdminister || user) && <DropdownMenuSeparator className="my-0" />}
      <div className="pt-1 pb-1.5">
        {canAdminister && (
          <DropdownMenuItem render={ROW} onClick={() => navigate("/admin")}>
            <Shield className="size-4" />
            Admin
          </DropdownMenuItem>
        )}
        {user && (
          <DropdownMenuItem render={ROW} onClick={() => logout.mutate()}>
            <LogOut className="size-4" />
            Sign out
          </DropdownMenuItem>
        )}
      </div>
    </>
  )
}

export function AccountMenu() {
  const { mode, user } = useAuth()
  if (mode !== "authenticated" || !user) return null

  const initials = user.username.slice(0, 2).toUpperCase()
  const trigger = <Button variant="dock" aria-label="Account" className="mt-1 mb-0.5" />
  return (
    <DropdownMenu>
      <Tooltip>
        <TooltipTrigger render={<DropdownMenuTrigger render={trigger} />}>
          <Avatar size="dock">
            <AvatarImage src={user.avatar_url ?? undefined} />
            <AvatarFallback>{initials}</AvatarFallback>
          </Avatar>
        </TooltipTrigger>
        <TooltipContent side="right">{user.username}</TooltipContent>
      </Tooltip>
      <DropdownMenuContent
        variant="pop"
        side="right"
        align="end"
        sideOffset={11}
        alignOffset={-4}
        className="w-59"
      >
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
        <AccountMenuItems />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
