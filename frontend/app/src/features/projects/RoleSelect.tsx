import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { ROLE_LABEL, type ProjectRole } from "@/lib/roles"

const ROLES: ProjectRole[] = ["viewer", "editor", "owner"]

export function RoleSelect({
  value,
  onChange,
  "aria-label": ariaLabel,
}: {
  value: ProjectRole
  onChange: (role: ProjectRole) => void
  "aria-label": string
}) {
  return (
    <Select value={value} onValueChange={(v) => v && onChange(v as ProjectRole)}>
      <SelectTrigger aria-label={ariaLabel} size="sm">
        {/* A never-opened select would render the raw enum, so resolve the label here. */}
        <SelectValue>{(v: ProjectRole | null) => (v ? ROLE_LABEL[v] : undefined)}</SelectValue>
      </SelectTrigger>
      <SelectContent>
        {ROLES.map((r) => (
          <SelectItem key={r} value={r}>
            {ROLE_LABEL[r]}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
