import { useState, type FormEvent } from "react"
import { Navigate } from "react-router"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { PasswordField } from "@/components/password-input"
import { isValidPassword } from "@/components/password-rule"
import { useSubmit } from "@/components/use-submit"
import { AuthLayout } from "./AuthLayout"
import { useSetup } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/lib/stores/auth"

export default function SetupPage() {
  const { setupRequired } = useAuth()

  const [username, setUsername] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const setup = useSetup()
  const { submit, pending, error } = useSubmit(setup, {
    // The setup response sets the session cookie, so the new admin lands signed in.
    onSuccess: () => window.location.assign("/"),
  })

  useDocumentTitle("Set up")

  // Only reachable while the users table is empty; otherwise there is nothing to set up.
  if (!setupRequired) return <Navigate to="/" replace />

  const valid = username.trim() && email.trim() && isValidPassword(password)

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    void submit({ username, email, password })
  }

  return (
    <AuthLayout
      title="Create the first admin"
      description="This account administers the deployment."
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
            />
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
              disabled={pending || setup.isSuccess || !valid}
            >
              Create admin account
            </Button>
          </Field>
        </FieldGroup>
      </form>
    </AuthLayout>
  )
}
