import { useState, type FormEvent } from "react"
import { Link, Navigate, useSearchParams } from "react-router"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { PasswordInput } from "@/components/password-input"
import { ApiError } from "@/lib/api/errors"
import { useSubmit } from "@/components/use-submit"
import { useVerifySignup } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/lib/stores/auth"
import { AuthLayout } from "./AuthLayout"

/**
 * Posts the token only on submit, so a mail scanner opening the link cannot spend it.
 * The sign-up password goes along, so only whoever chose it can activate the account.
 */
export default function VerifyPage() {
  const { mode, registrationEnabled, setupRequired, version } = useAuth()
  const approvalRequired = version?.auth?.registration_approval ?? true
  const [params] = useSearchParams()
  const token = params.get("token") ?? ""
  const verify = useVerifySignup()
  const { submit, pending, error } = useSubmit(verify, {
    onSuccess: (data) => {
      if (data.status === "active") window.location.assign("/")
    },
  })
  const [password, setPassword] = useState("")
  useDocumentTitle("Finish your sign-up")

  if (setupRequired) return <Navigate to="/setup" replace />

  const code = verify.error instanceof ApiError ? verify.error.code : undefined
  const invalid = !token || code === "verification_token_invalid"
  const conflict = code === "signup_conflict"

  // The texts and buttons below depend on the server's settings, unknown until it answers.
  if (mode === "loading") return null

  if (verify.data?.status === "pending") {
    return (
      <AuthLayout
        title="Your account is waiting"
        description="An admin has to approve it before you can sign in."
      >
        <Button variant="outline" size="lg" className="w-full" render={<Link to="/login" />}>
          Sign in
        </Button>
      </AuthLayout>
    )
  }

  if (invalid) {
    return (
      <AuthLayout title="This link is not valid any more">
        <div className="flex flex-col gap-3">
          {registrationEnabled && (
            <Button size="lg" className="w-full" render={<Link to="/register" />}>
              Sign up
            </Button>
          )}
          <Button variant="outline" size="lg" className="w-full" render={<Link to="/login" />}>
            Sign in
          </Button>
        </div>
      </AuthLayout>
    )
  }

  if (conflict) {
    return (
      <AuthLayout title="Could not confirm" description={error ?? ""}>
        <Button variant="outline" size="lg" className="w-full" render={<Link to="/register" />}>
          Create account
        </Button>
      </AuthLayout>
    )
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!password) return
    void submit({ token, password })
  }

  return (
    <AuthLayout
      title="Finish your sign-up"
      description={
        approvalRequired
          ? "Enter the password you chose. It finishes your sign-up. An admin approves your account next."
          : "Enter the password you chose. It finishes your sign-up and signs you in."
      }
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <FieldGroup className="gap-3">
          <Field>
            <FieldLabel htmlFor="verify-password">Password</FieldLabel>
            <PasswordInput
              size="lg"
              id="verify-password"
              autoComplete="current-password"
              aria-invalid={code === "signup_password_mismatch"}
              value={password}
              onChange={setPassword}
            />
          </Field>
          {error && <FieldError>{error}</FieldError>}
          <Field>
            <Button
              type="submit"
              size="lg"
              className="w-full"
              disabled={pending || verify.isSuccess || !password}
            >
              {pending && <Loader2 className="size-4 animate-spin" />}
              Finish sign-up
            </Button>
          </Field>
        </FieldGroup>
        <div className="text-center text-sm text-muted-foreground">
          Forgot your password?{" "}
          <Link to="/register" className="text-foreground underline underline-offset-2">
            Sign up again
          </Link>
        </div>
      </form>
    </AuthLayout>
  )
}
