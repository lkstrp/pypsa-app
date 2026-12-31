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
import { ResendForm } from "./ResendForm"

/**
 * Posts the token only on submit, so a mail scanner opening the link cannot spend it.
 * The sign-up password goes along, so only whoever chose it can activate the account.
 */
export default function VerifyPage() {
  const { setupRequired } = useAuth()
  const [params] = useSearchParams()
  const token = params.get("token") ?? ""
  const verify = useVerifySignup()
  const { submit, pending, error } = useSubmit(verify)
  const [sent, setSent] = useState<string | null>(null)
  const [password, setPassword] = useState("")
  useDocumentTitle("Confirm email")

  if (setupRequired) return <Navigate to="/setup" replace />

  const code = verify.error instanceof ApiError ? verify.error.code : undefined
  const invalid = !token || code === "verification_token_invalid"
  const conflict = code === "signup_conflict"

  if (verify.data) {
    return (
      <AuthLayout
        title="Email confirmed"
        description={
          verify.data.status === "active"
            ? "Your account is ready. You can sign in now"
            : "Your account now awaits administrator approval. You will be able to sign in once it is approved"
        }
      >
        <Button variant="outline" size="lg" className="w-full" render={<Link to="/login" />}>
          Sign in
        </Button>
      </AuthLayout>
    )
  }

  if (invalid) {
    return (
      <AuthLayout
        title={sent ? "Check your inbox" : token ? "Link invalid or expired" : "Get a new link"}
        description={sent ?? "Enter your email address to get a new link"}
      >
        {!sent && <ResendForm onSent={setSent} />}
        <Button variant="outline" size="lg" className="w-full" render={<Link to="/login" />}>
          Sign in
        </Button>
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
    <AuthLayout title="Confirm your email" description="Enter your sign-up password">
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <FieldGroup className="gap-3">
          <Field>
            <FieldLabel htmlFor="verify-password">Password</FieldLabel>
            <PasswordInput
              size="lg"
              id="verify-password"
              autoComplete="current-password"
              value={password}
              onChange={setPassword}
            />
          </Field>
          {error && <FieldError>{error}</FieldError>}
          <Field>
            <Button type="submit" size="lg" className="w-full" disabled={pending || !password}>
              {pending && <Loader2 className="size-4 animate-spin" />}
              Confirm email
            </Button>
          </Field>
        </FieldGroup>
      </form>
    </AuthLayout>
  )
}
