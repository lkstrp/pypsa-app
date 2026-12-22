/** The Settings dialog's own section panes, the ones not borrowed from elsewhere. */
import { useState, type FormEvent } from "react"
import { Loader2, Monitor, Moon, Sun } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldLabel } from "@/components/ui/field"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { PasswordField, PasswordInput } from "@/components/password-input"
import { isValidPassword } from "@/components/password-rule"
import { useChangePassword } from "@/lib/api/queries"
import { humanize } from "@/lib/format"
import { useAuth } from "@/lib/stores/auth"
import { InstanceSettings } from "@/features/instance-settings"
import { UsageSection } from "@/features/usage"
import { useThemeStore, type Theme } from "@/lib/theme"

export function GeneralSection() {
  const { theme, setTheme } = useThemeStore()
  return (
    <div className="flex items-center justify-between gap-5 px-4 py-3">
      <div>
        <div className="font-medium" id="theme-setting">
          Theme
        </div>
        <div className="text-xs text-muted-foreground">
          Light, dark, or whatever your system uses
        </div>
      </div>
      <ToggleGroup
        aria-labelledby="theme-setting"
        variant="segmented"
        value={[theme]}
        onValueChange={(v) => v[0] && setTheme(v[0] as Theme)}
      >
        <ToggleGroupItem value="light">
          <Sun className="size-4" />
          Light
        </ToggleGroupItem>
        <ToggleGroupItem value="dark">
          <Moon className="size-4" />
          Dark
        </ToggleGroupItem>
        <ToggleGroupItem value="system">
          <Monitor className="size-4" />
          System
        </ToggleGroupItem>
      </ToggleGroup>
    </div>
  )
}

/** Only offered with a real session, since a deployment without auth has no password. */
export function AccountSection() {
  const [current, setCurrent] = useState("")
  const [next, setNext] = useState("")
  const [confirm, setConfirm] = useState("")
  const [changed, setChanged] = useState(false)
  const change = useChangePassword()

  const mismatch = confirm.length > 0 && next !== confirm
  const valid = current.length > 0 && isValidPassword(next) && next === confirm

  /** Wraps a setter so the success line goes on the next edit. */
  const edit = (set: (v: string) => void) => (v: string) => {
    setChanged(false)
    set(v)
  }

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    change.mutate(
      { current_password: current, new_password: next },
      {
        onSuccess: () => {
          setCurrent("")
          setNext("")
          setConfirm("")
          setChanged(true)
        },
      },
    )
  }

  return (
    <form onSubmit={submit} className="flex max-w-85 flex-col gap-3 p-4">
      <Field>
        <FieldLabel htmlFor="current-password">Current password</FieldLabel>
        <PasswordInput
          id="current-password"
          autoComplete="current-password"
          value={current}
          onChange={edit(setCurrent)}
        />
      </Field>
      <PasswordField
        id="new-password"
        label="New password"
        autoComplete="new-password"
        value={next}
        onChange={edit(setNext)}
      />
      <Field>
        <FieldLabel htmlFor="confirm-password">Confirm new password</FieldLabel>
        <PasswordInput
          id="confirm-password"
          autoComplete="new-password"
          value={confirm}
          onChange={edit(setConfirm)}
          aria-invalid={mismatch}
        />
        {mismatch && <FieldError>Passwords do not match.</FieldError>}
      </Field>
      <Button type="submit" className="w-fit" disabled={!valid || change.isPending}>
        {change.isPending && <Loader2 className="size-4 animate-spin" />}
        Change password
      </Button>
      {changed && (
        <p role="status" className="text-sm text-muted-foreground">
          Password changed.
        </p>
      )}
    </form>
  )
}

export function AboutSection() {
  const { version, mode, user, authEnabled } = useAuth()
  return (
    <dl data-slot="settings-about" className="px-4 py-3 text-sm wrap-anywhere">
      <dt className="text-muted-foreground">App version</dt>
      <dd className="font-mono">{version?.version ?? "–"}</dd>
      <dt className="text-muted-foreground">PyPSA version</dt>
      <dd className="font-mono">{version?.pypsa_version ?? "–"}</dd>
      <dt className="text-muted-foreground">Mode</dt>
      <dd>{version?.mode ? humanize(version.mode) : "–"}</dd>
      <dt className="text-muted-foreground">Runs enabled</dt>
      <dd>{version?.runs_enabled ? "yes" : "no"}</dd>
      <dt className="text-muted-foreground">Session</dt>
      <dd>
        {!authEnabled
          ? "authentication disabled"
          : user
            ? `${user.username} (${humanize(user.role)}, ${humanize(user.status)})`
            : mode}
      </dd>
    </dl>
  )
}

/** The shared Usage and Instance panels carry no inset of their own, so the card gets one. */
export function UsageCard() {
  return (
    <div className="p-4">
      <UsageSection />
    </div>
  )
}

export function InstanceCard() {
  return (
    <div className="p-4">
      <InstanceSettings />
    </div>
  )
}
