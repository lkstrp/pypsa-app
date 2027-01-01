/** The labelled input for a new username, shared by every form that creates an account. */
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"

const RULE = "1 to 64 letters (A to Z), digits, dots, dashes and underscores."
// The server's trimmed rule, dash escaped or browsers silently ignore the `v`-flag pattern.
const PATTERN = String.raw`\s*[A-Za-z0-9._\-]{1,64}\s*`

interface UsernameFieldProps {
  id: string
  value: string
  onChange: (value: string) => void
  autoComplete?: string
  autoFocus?: boolean
  size?: "default" | "lg"
}

export function UsernameField({
  id,
  value,
  onChange,
  autoComplete,
  autoFocus,
  size,
}: UsernameFieldProps) {
  const ruleId = `${id}-rule`
  return (
    <Field>
      <FieldLabel htmlFor={id}>Username</FieldLabel>
      <Input
        size={size}
        id={id}
        autoComplete={autoComplete}
        autoFocus={autoFocus}
        required
        pattern={PATTERN}
        title={RULE}
        aria-describedby={ruleId}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      <FieldDescription id={ruleId}>{RULE}</FieldDescription>
    </Field>
  )
}
