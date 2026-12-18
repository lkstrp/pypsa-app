import { cn } from "@/lib/utils"

function Skeleton({
  className,
  variant = "default",
  ...props
}: React.ComponentProps<"div"> & { variant?: "default" | "ground" }) {
  return (
    <div
      data-slot="skeleton"
      data-variant={variant}
      className={cn(
        "rounded-[6px]",
        variant === "ground" ? "shrink-0 bg-foreground/9" : "animate-pulse bg-muted",
        className,
      )}
      {...props}
    />
  )
}

export { Skeleton }
