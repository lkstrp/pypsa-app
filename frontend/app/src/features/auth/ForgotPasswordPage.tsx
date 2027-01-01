import { useState, type FormEvent } from "react"
import { Link, Navigate } from "react-router"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { useSubmit } from "@/components/use-submit"
import { useForgotPassword } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { useAuth } from "@/lib/stores/auth"
import { AuthLayout } from "./AuthLayout"

/** Asks for a link to choose a new password. The server never says whether the address has an account. */
export default function ForgotPasswordPage() {
  const { mode, authEnabled, setupRequired, version } = useAuth()
  const [email, setEmail] = useState("")
  const forgot = useForgotPassword()
  const { submit, pending, error } = useSubmit(forgot)

  useDocumentTitle("Forgot your password?")

  // Every decision below needs the server's answer.
  if (mode === "loading" || mode === "error") return null
  if (setupRequired) return <Navigate to="/setup" replace />
  // A signed-in browser stays, since a refused reset link sends it here for a new one.
  if (!authEnabled) return <Navigate to="/" replace />

  const backToSignIn = (
    <Button variant="outline" size="lg" className="w-full" render={<Link to="/login" />}>
      Sign in
    </Button>
  )

  if (!version?.auth.password_reset_by_mail) {
    return (
      <AuthLayout
        title="Forgot your password?"
        description="Ask your administrator for a new password."
      >
        {backToSignIn}
      </AuthLayout>
    )
  }

  if (forgot.isSuccess) {
    return (
      <AuthLayout
        title="Check your inbox"
        description={`If an active account with the confirmed address ${email} exists, a link is on its way. It is valid for one hour.`}
      >
        <div className="flex flex-col gap-4">
          {backToSignIn}
          <p className="text-sm text-muted-foreground">
            One address gets at most three mails in an hour. If none arrives, an administrator can
            help.
          </p>
        </div>
      </AuthLayout>
    )
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!email.trim()) return
    void submit({ email })
  }

  return (
    <AuthLayout
      title="Forgot your password?"
      description="Enter your email address. We send you a link to choose a new one."
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <FieldGroup className="gap-3">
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
          {error && <FieldError>{error}</FieldError>}
          <Field>
            <Button type="submit" size="lg" className="w-full" disabled={pending || !email.trim()}>
              {pending && <Loader2 className="size-4 animate-spin" />}
              Send link
            </Button>
          </Field>
        </FieldGroup>
        <div className="text-center text-sm text-muted-foreground">
          Remember it after all?{" "}
          <Link to="/login" className="text-foreground underline underline-offset-2">
            Sign in
          </Link>
        </div>
      </form>
    </AuthLayout>
  )
}
