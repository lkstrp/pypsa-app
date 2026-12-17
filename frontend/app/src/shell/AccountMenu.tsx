/** The avatar's menu: theme, Admin for administrators, Sign out. */
import { LogOut, Monitor, Moon, Shield, Sun } from "lucide-react"
import { useNavigate } from "react-router"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useLogout } from "@/lib/api/queries"
import { useThemeStore, type Theme } from "@/lib/theme"
import { useAuth } from "@/lib/stores/auth"

const THEMES = [
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
  { value: "system", label: "System", icon: Monitor },
] as const

/** The theme radio, Admin and Sign out, shared by the avatar menu and the mobile menu. */
export function AccountMenuItems() {
  const { canAdminister, user } = useAuth()
  const { theme, setTheme } = useThemeStore()
  const navigate = useNavigate()
  const logout = useLogout()
  return (
    <>
      <DropdownMenuGroup>
        <DropdownMenuLabel>Theme</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={theme} onValueChange={(v) => setTheme(v as Theme)}>
          {THEMES.map(({ value, label, icon: Icon }) => (
            <DropdownMenuRadioItem key={value} value={value}>
              <Icon className="size-4" />
              {label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuGroup>
      <DropdownMenuSeparator />
      {canAdminister && (
        <DropdownMenuItem onClick={() => navigate("/admin")}>
          <Shield className="size-4" />
          Admin
        </DropdownMenuItem>
      )}
      {user && (
        <DropdownMenuItem onClick={() => logout.mutate()}>
          <LogOut className="size-4" />
          Sign out
        </DropdownMenuItem>
      )}
    </>
  )
}

export function AccountMenu() {
  const { mode, user } = useAuth()
  if (mode !== "authenticated" || !user) return null

  const trigger = <Button variant="ghost" size="icon" aria-label="Account" />
  return (
    <DropdownMenu>
      <Tooltip>
        <TooltipTrigger render={<DropdownMenuTrigger render={trigger} />}>
          <Avatar className="size-7">
            <AvatarImage src={user.avatar_url ?? undefined} />
            <AvatarFallback className="text-xs">
              {user.username.slice(0, 2).toUpperCase()}
            </AvatarFallback>
          </Avatar>
        </TooltipTrigger>
        <TooltipContent side="right">{user.username}</TooltipContent>
      </Tooltip>
      <DropdownMenuContent side="right" align="end" className="min-w-56">
        {/* GroupLabel must sit inside a Group or Base UI throws (error #31). */}
        <DropdownMenuGroup>
          <DropdownMenuLabel className="grid text-left leading-tight font-normal">
            <span className="truncate font-medium">{user.username}</span>
            <span className="truncate text-xs text-muted-foreground">{user.email}</span>
          </DropdownMenuLabel>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <AccountMenuItems />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
