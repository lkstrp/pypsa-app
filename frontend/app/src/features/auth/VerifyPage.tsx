import { useState } from "react"
import { Link, useSearchParams } from "react-router"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup } from "@/components/ui/field"
import { ApiError } from "@/lib/api/errors"
import { useSubmit } from "@/components/use-submit"
import { useVerifySignup } from "@/lib/api/queries"
import { useDocumentTitle } from "@/lib/document-title"
import { AuthLayout } from "./AuthLayout"
import { ResendForm } from "./ResendForm"

/** Posts the token only on button press, so a mail scanner opening the link cannot spend it. */
export default function VerifyPage() {
  const [params] = useSearchParams()
  const token = params.get("token") ?? ""
  const verify = useVerifySignup()
  const { submit, pending, error } = useSubmit(verify)
  const [sent, setSent] = useState<string | null>(null)
  useDocumentTitle("Confirm email")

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
        <Button variant="outline" render={<Link to="/login" />}>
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
        <Button variant="outline" render={<Link to="/login" />}>
          Sign in
        </Button>
      </AuthLayout>
    )
  }

  if (conflict) {
    return (
      <AuthLayout title="Could not confirm" description={error ?? ""}>
        <Button variant="outline" render={<Link to="/register" />}>
          Create account
        </Button>
      </AuthLayout>
    )
  }

  return (
    <AuthLayout title="Confirm your email" description="Press the button to finish signing up">
      <FieldGroup>
        {error && <FieldError>{error}</FieldError>}
        <Field>
          <Button disabled={pending} onClick={() => void submit({ token })}>
            {pending && <Loader2 className="size-4 animate-spin" />}
            Confirm email
          </Button>
        </Field>
      </FieldGroup>
    </AuthLayout>
  )
}
