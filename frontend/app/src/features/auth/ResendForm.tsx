/** Asks for a new verification link, reporting the uniform server reply via `onSent`. */
import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Field, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { useSubmit } from "@/components/use-submit"
import { useResendVerification } from "@/lib/api/queries"

export function ResendForm({
  initialEmail = "",
  onSent,
}: {
  initialEmail?: string
  onSent: (message: string) => void
}) {
  const [email, setEmail] = useState(initialEmail)
  const resend = useResendVerification()
  const { submit, pending, error } = useSubmit(resend, {
    onSuccess: (data) => onSent(data.message),
  })

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!email.trim()) return
    void submit({ email })
  }

  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-4">
      <FieldGroup className="gap-3">
        <Field>
          <FieldLabel htmlFor="resend-email">Email</FieldLabel>
          <Input
            size="lg"
            id="resend-email"
            type="email"
            autoComplete="email"
            placeholder="you@example.org"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </Field>
        {error && <FieldError>{error}</FieldError>}
        <Field>
          <Button type="submit" size="lg" className="w-full" disabled={pending || !email.trim()}>
            {pending && <Loader2 className="size-4 animate-spin" />}
            Send a new link
          </Button>
        </Field>
      </FieldGroup>
    </form>
  )
}
