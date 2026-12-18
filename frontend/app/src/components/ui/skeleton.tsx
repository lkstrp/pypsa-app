import { cva, type VariantProps } from "class-variance-authority"

import { cn } from "@/lib/utils"

const skeletonVariants = cva("", {
  variants: {
    variant: { default: "animate-pulse bg-muted", ground: "shrink-0 bg-foreground/9" },
    shape: { default: "rounded-[6px]", pill: "rounded-full", block: "rounded-lg" },
  },
  defaultVariants: { variant: "default", shape: "default" },
})

function Skeleton({
  className,
  variant = "default",
  shape,
  ...props
}: React.ComponentProps<"div"> & VariantProps<typeof skeletonVariants>) {
  return (
    <div
      data-slot="skeleton"
      data-variant={variant}
      className={cn(skeletonVariants({ variant, shape }), className)}
      {...props}
    />
  )
}

export { Skeleton }
