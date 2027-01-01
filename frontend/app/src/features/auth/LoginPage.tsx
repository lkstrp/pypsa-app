import { useState, type FormEvent } from "react"
import { Link, Navigate, useSearchParams } from "react-router"
import { Eye, EyeOff } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { IconButton } from "@/components/icon-button"
import { useSubmit } from "@/components/use-submit"
import { AuthLayout } from "./AuthLayout"
import { useLogin } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/lib/stores/auth"
import { safeNext } from "./next"

export default function LoginPage() {
  const { mode, setupRequired, registrationEnabled, version } = useAuth()
  // Undefined until the server answers, which hides both ways to a new password.
  const resetByMail = version?.auth.password_reset_by_mail
  const [searchParams] = useSearchParams()
  const next = safeNext(searchParams.get("next"))
  const [identifier, setIdentifier] = useState("")
  const [password, setPassword] = useState("")
  const [showPassword, setShowPassword] = useState(false)
  const login = useLogin()
  const { submit, pending, error } = useSubmit(login, {
    // A correct password on an unapproved account comes back 403 with code "account_pending".
    message: (err) => {
      if (err.code === "account_pending")
        return "Your account is awaiting approval by an administrator."
      if (err.status === 401) return "Incorrect username or password."
    },
    onSuccess: () => window.location.assign(next),
  })

  useDocumentTitle("Sign in")

  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "authenticated") return <Navigate to={next} replace />

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    void submit({ identifier, password })
  }

  return (
    <AuthLayout title="Sign in to your account" description="Enter your credentials to continue">
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <FieldGroup className="gap-3">
          <Field>
            <FieldLabel htmlFor="identifier">Username or email</FieldLabel>
            <Input
              size="lg"
              id="identifier"
              autoComplete="username"
              required
              value={identifier}
              onChange={(e) => setIdentifier(e.target.value)}
            />
          </Field>
          <Field>
            <div className="flex items-center">
              <FieldLabel htmlFor="password">Password</FieldLabel>
              {resetByMail && (
                <Link
                  to="/forgot-password"
                  className="ml-auto text-xs text-muted-foreground underline underline-offset-2"
                >
                  Forgot your password?
                </Link>
              )}
            </div>
            <div className="relative">
              <Input
                size="lg"
                id="password"
                type={showPassword ? "text" : "password"}
                autoComplete="current-password"
                required
                className="pr-10"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <IconButton
                label={showPassword ? "Hide password" : "Show password"}
                type="button"
                variant="muted"
                size="icon-xs"
                onClick={() => setShowPassword((v) => !v)}
                className="absolute inset-y-0 right-1.5 my-auto"
              >
                {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
              </IconButton>
            </div>
            {resetByMail === false && (
              <FieldDescription>Ask your administrator for a new password.</FieldDescription>
            )}
          </Field>
          {error && <FieldError className="-mt-1 text-xs">{error}</FieldError>}
          <Field>
            <Button
              type="submit"
              size="lg"
              className="w-full"
              disabled={pending || login.isSuccess}
            >
              Sign in
            </Button>
          </Field>
        </FieldGroup>
        {registrationEnabled && (
          <div className="text-center text-sm text-muted-foreground">
            Don't have an account?{" "}
            <Link to="/register" className="text-foreground underline underline-offset-2">
              Sign up
            </Link>
          </div>
        )}
      </form>
    </AuthLayout>
  )
}
