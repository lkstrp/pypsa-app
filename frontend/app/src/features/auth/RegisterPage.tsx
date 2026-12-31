import { useState, type FormEvent } from "react"
import { Link, Navigate } from "react-router"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { PasswordField } from "@/components/password-input"
import { isValidPassword } from "@/components/password-rule"
import { useSubmit } from "@/components/use-submit"
import { AuthLayout } from "./AuthLayout"
import { USERNAME_RULE, hasForbiddenUsernameChar } from "./username-rule"
import { useRegister } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/lib/stores/auth"

export default function RegisterPage() {
  const { mode, setupRequired, registrationEnabled, version } = useAuth()
  // Approval off means the account is usable immediately, so the success screen must not promise a wait.
  const approvalRequired = version?.auth?.registration_approval ?? true
  const verifyEmail = version?.auth?.registration_verify_email ?? false

  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [sentAgain, setSentAgain] = useState(false)
  const [done, setDone] = useState<"verify_email" | "pending" | "active" | null>(null)
  const register = useRegister()
  const { submit, pending, error } = useSubmit(register, {
    onSuccess: (data) => {
      // `done` is still the earlier answer here, so only a resend sets this.
      setSentAgain(done === "verify_email")
      setDone(data.outcome)
    },
  })

  useDocumentTitle("Register")

  // The store boots with mode "loading" and registrationEnabled false, so
  // deciding on either before /version resolves would bounce a fresh,
  // anonymous visit to /login before it ever saw this page.
  if (mode === "loading" || mode === "error") return null
  if (setupRequired) return <Navigate to="/setup" replace />
  if (mode === "authenticated") return <Navigate to="/" replace />
  // Registration can be off even when auth is on; the route stays, the form does not.
  if (!registrationEnabled) return <Navigate to="/login" replace />

  const usernameInvalid = hasForbiddenUsernameChar(username)
  const valid = username.trim() && !usernameInvalid && email.trim() && isValidPassword(password)

  const send = () => void submit({ username, email, password })

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    send()
  }

  if (done === "verify_email") {
    return (
      <AuthLayout
        title="Check your inbox"
        description={
          sentAgain
            ? `We sent another link to ${email}. One address gets at most three mails in an hour.`
            : `We sent a link to ${email}. It expires in 24 hours.`
        }
      >
        <div className="flex flex-col gap-3">
          {error && <FieldError>{error}</FieldError>}
          <Button size="lg" className="w-full" disabled={pending} onClick={send}>
            {pending && <Loader2 className="size-4 animate-spin" />}
            Send again
          </Button>
          <Button variant="outline" size="lg" className="w-full" render={<Link to="/login" />}>
            Sign in
          </Button>
        </div>
      </AuthLayout>
    )
  }

  if (done) {
    return (
      <AuthLayout
        title="Account created"
        description={
          done === "pending"
            ? "Your account was created and is awaiting approval by an administrator. You will be able to sign in once it is approved"
            : "Your account was created. You can sign in now"
        }
      >
        <Button variant="outline" size="lg" className="w-full" render={<Link to="/login" />}>
          Sign in
        </Button>
      </AuthLayout>
    )
  }

  return (
    <AuthLayout
      title="Create an account"
      description={
        verifyEmail
          ? "You will need to confirm your email address before you can sign in"
          : approvalRequired
            ? "New accounts need admin approval"
            : "You can sign in right away"
      }
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <FieldGroup className="gap-3">
          <Field>
            <FieldLabel htmlFor="username">Username</FieldLabel>
            <Input
              size="lg"
              id="username"
              autoComplete="username"
              required
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              aria-invalid={usernameInvalid}
            />
            {usernameInvalid && <FieldError>{USERNAME_RULE}</FieldError>}
          </Field>
          <Field>
            <FieldLabel htmlFor="email">Email</FieldLabel>
            <Input
              size="lg"
              id="email"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </Field>
          <PasswordField
            id="password"
            label="Password"
            autoComplete="new-password"
            value={password}
            onChange={setPassword}
            size="lg"
          />
          {error && <FieldError>{error}</FieldError>}
          <Field>
            <Button
              type="submit"
              size="lg"
              className="w-full"
              disabled={pending || register.isSuccess || !valid}
            >
              Create account
            </Button>
          </Field>
        </FieldGroup>
        <div className="text-center text-sm text-muted-foreground">
          Already have an account?{" "}
          <Link to="/login" className="text-foreground underline underline-offset-2">
            Sign in
          </Link>
        </div>
      </form>
    </AuthLayout>
  )
}
