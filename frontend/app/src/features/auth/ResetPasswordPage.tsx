import { useState, type FormEvent } from "react"
import { Link, useLocation } from "react-router"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup } from "@/components/ui/field"
import { PasswordField } from "@/components/password-input"
import { isValidPassword } from "@/components/password-rule"
import { useSubmit } from "@/components/use-submit"
import { ApiError } from "@/lib/api/errors"
import { useRedeemReset } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/lib/stores/auth"
import { AuthLayout } from "./AuthLayout"

/**
 * Behind the mailed link, which carries the token in the fragment. It is posted only on submit,
 * so a mail program opening the link cannot spend it. A signed-in browser may use it as well.
 */
export default function ResetPasswordPage() {
  const { hash } = useLocation()
  const token = new URLSearchParams(hash.slice(1)).get("token") ?? ""
  // Another link opened in the same tab changes only the fragment, so the key starts it over.
  return <ResetPassword key={token} token={token} />
}

function ResetPassword({ token }: { token: string }) {
  const { mode, version } = useAuth()
  const [password, setPassword] = useState("")
  const redeem = useRedeemReset()
  const { submit, pending, error } = useSubmit(redeem)

  useDocumentTitle("Choose a new password")

  // Whether a new link can be offered is unknown until the server answers.
  if (mode === "loading") return null

  if (redeem.isSuccess) {
    return (
      <AuthLayout
        title="Your password is changed"
        description="All your sign-ins have ended. Sign in with the new password."
      >
        {/* A full page load, since a cached signed-in state would redirect away from the login. */}
        <Button size="lg" className="w-full" onClick={() => window.location.assign("/login")}>
          Sign in
        </Button>
      </AuthLayout>
    )
  }

  const code = redeem.error instanceof ApiError ? redeem.error.code : undefined
  if (!token || code === "password_reset_token_invalid") {
    return (
      <AuthLayout title="This link is not valid any more">
        <div className="flex flex-col gap-3">
          {version?.auth.password_reset_by_mail && (
            <Button size="lg" className="w-full" render={<Link to="/forgot-password" />}>
              Send a new link
            </Button>
          )}
          <Button variant="outline" size="lg" className="w-full" render={<Link to="/login" />}>
            Sign in
          </Button>
        </div>
      </AuthLayout>
    )
  }

  const valid = isValidPassword(password)
  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!valid) return
    void submit({ token, password })
  }

  return (
    <AuthLayout
      title="Choose a new password"
      description="It ends all your sign-ins. You sign in again with the new password."
    >
      <form onSubmit={onSubmit}>
        <FieldGroup className="gap-3">
          <PasswordField
            id="password"
            label="New password"
            autoComplete="new-password"
            value={password}
            onChange={setPassword}
            size="lg"
          />
          {error && <FieldError>{error}</FieldError>}
          <Field>
            <Button type="submit" size="lg" className="w-full" disabled={pending || !valid}>
              {pending && <Loader2 className="size-4 animate-spin" />}
              Change password
            </Button>
          </Field>
        </FieldGroup>
      </form>
    </AuthLayout>
  )
}
