import { Link } from "react-router"
import { buttonVariants } from "@/components/ui/button-variants"
import { cn } from "@/lib/utils"
import { modelsTarget } from "@/lib/model-names"
import { useAuth } from "@/lib/stores/auth"

/**
 * Points a user who may change the model settings at them, else tells them
 * to ask an admin. `className` is layout only: the link carries its own underline,
 * or, as `variant="button"`, the small outline button look of a sibling action.
 */
export function ModelSettingsHint({
  link,
  ask,
  className,
  variant = "link",
}: {
  link: string
  ask: string
  className?: string
  variant?: "link" | "button"
}) {
  const { modelManagement } = useAuth()
  if (modelManagement) {
    const classes = cn(
      variant === "button"
        ? buttonVariants({ variant: "outline", size: "xs" })
        : "underline underline-offset-2",
      className,
    )
    return (
      <Link to={modelsTarget(modelManagement)} className={classes}>
        {link}
      </Link>
    )
  }
  return <span className={className}>{ask}</span>
}
