/** The console's top bar, with the sections, the theme toggle and the Evals sub-tabs. */
import { useEffect, useState, type ReactNode } from "react"
import { Moon, Sun } from "lucide-react"
import { Link, NavLink, useLocation } from "react-router"
import { Button } from "@/components/ui/button"
import { useReviewQueue } from "@/lib/api/queries"

const STORAGE_KEY = "console-theme"

type Theme = "light" | "dark"

function storedTheme(): Theme | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    return raw === "dark" || raw === "light" ? raw : null
  } catch {
    return null // unreadable storage, fall through to the system preference
  }
}

function systemTheme(): Theme {
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"
}

/** Persisted light/dark state, defaulting to the OS preference. */
function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => storedTheme() ?? systemTheme())

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark")
  }, [theme])

  const toggle = () => {
    setTheme((current) => {
      const next: Theme = current === "dark" ? "light" : "dark"
      try {
        localStorage.setItem(STORAGE_KEY, next)
      } catch {
        // unwritable storage, the choice just won't persist
      }
      return next
    })
  }

  return { theme, toggle }
}

const NAV = [
  { to: "/", label: "Overview", end: true },
  { to: "/evals/batches", label: "Evals", end: false, match: "/evals" },
  { to: "/sessions", label: "Sessions", end: false },
  { to: "/graph", label: "Graph", end: false },
  { to: "/inbox", label: "Inbox", end: false },
  { to: "/settings", label: "Settings", end: false },
]

const EVALS_TABS = [
  { to: "/evals/batches", label: "Batches" },
  { to: "/evals/schedules", label: "Schedules" },
]

const linkClass = ({ isActive }: { isActive: boolean }) =>
  isActive
    ? "shrink-0 rounded-md bg-accent px-2 py-1 font-medium text-foreground"
    : "shrink-0 rounded-md px-2 py-1 text-muted-foreground hover:text-foreground"

function SessionsTabs() {
  const { data } = useReviewQueue()
  return (
    <nav aria-label="Sessions" className="flex items-center gap-1 border-t border-border px-3 py-1 text-sm">
      <NavLink to="/sessions" end className={linkClass}>
        All sessions
      </NavLink>
      <NavLink to="/sessions/review" className={linkClass}>
        {data ? `Review queue · ${data.labelled} of ${data.total}` : "Review queue"}
      </NavLink>
    </nav>
  )
}

interface HeaderProps {
  breadcrumb?: ReactNode
  children?: ReactNode
}

export function Header({ breadcrumb, children }: HeaderProps) {
  const { theme, toggle } = useTheme()
  const { pathname } = useLocation()
  const inSessions = pathname === "/sessions" || pathname === "/sessions/review"
  const inEvals = pathname === "/evals" || pathname.startsWith("/evals/")

  return (
    <header className="shrink-0 border-b border-border bg-chrome">
      <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-2 gap-y-1 px-3 py-1">
        <div className="flex min-w-0 max-w-full items-center gap-4">
          <span className="text-sm font-semibold">Console</span>
          <nav aria-label="Main" className="flex min-w-0 items-center gap-1 overflow-x-auto text-sm whitespace-nowrap">
            {NAV.map(({ to, label, end, match }) =>
              match ? (
                <Link
                  key={to}
                  to={to}
                  className={linkClass({ isActive: inEvals })}
                  aria-current={inEvals ? "page" : undefined}
                >
                  {label}
                </Link>
              ) : (
                <NavLink key={to} to={to} end={end} className={linkClass}>
                  {label}
                </NavLink>
              ),
            )}
          </nav>
        </div>
        <div className="flex items-center gap-2">
          {children}
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
            onClick={toggle}
          >
            {theme === "dark" ? <Sun /> : <Moon />}
          </Button>
        </div>
      </div>
      {inEvals && (
        <nav aria-label="Evals" className="flex items-center gap-1 border-t border-border px-3 py-1 text-sm">
          {EVALS_TABS.map(({ to, label }) => (
            <NavLink key={to} to={to} className={linkClass}>
              {label}
            </NavLink>
          ))}
        </nav>
      )}
      {inSessions && <SessionsTabs />}
      {breadcrumb && (
        <div className="flex min-w-0 items-center gap-2 truncate border-t border-border px-3 py-1 text-sm font-medium">
          {breadcrumb}
        </div>
      )}
    </header>
  )
}
