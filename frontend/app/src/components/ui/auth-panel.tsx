import pypsaLogo from "@/assets/pypsa-logo.svg"
import { cn } from "@/lib/utils"

/** The muted logo panel on the right of the signed-out pages, hidden below `lg`. */
function AuthPanel({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="auth-panel"
      className={cn("relative hidden bg-muted lg:block", className)}
      {...props}
    >
      <div className="absolute inset-0 flex items-center justify-center p-24">
        <img src={pypsaLogo} alt="PyPSA" className="h-full w-full object-contain" />
      </div>
    </div>
  )
}

/**
 * Auth-only tuning of the shared field parts to the boards: 5px label gap, 10px text indent,
 * page-coloured control fill in dark mode and small hint and error lines.
 */
const AUTH_FIELDS = [
  "[&_[data-slot=field]]:gap-[5px]",
  "[&_[data-slot=input]]:px-[9px]",
  "[&_[data-slot=input-group-control]]:px-[9px]",
  "dark:[&_[data-slot=input]]:bg-background",
  "dark:[&_[data-slot=input-group]]:bg-background",
  // The hover fill stays the variant's.
  "dark:[&_[data-slot=button][data-variant=outline]:not(:hover)]:bg-background",
  "[&_[data-slot=field-description]]:text-xs",
  "[&_[data-slot=field-error]]:text-xs [&_[data-slot=field-error]]:leading-normal",
].join(" ")

function AuthForm({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="auth-form"
      className={cn("flex flex-col gap-2", AUTH_FIELDS, className)}
      {...props}
    />
  )
}

export { AuthForm, AuthPanel }
