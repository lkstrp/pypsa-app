/** The two-column shell every signed-out page shares: form left, logo panel right. */
import type { ReactNode } from "react"
import pypsaLogo from "@/assets/pypsa-logo.svg"
import { AuthForm, AuthPanel } from "@/components/ui/auth-panel"

export function AuthLayout({
  title,
  description,
  children,
}: {
  title: string
  description?: string
  children: ReactNode
}) {
  return (
    <div className="grid min-h-svh text-sm lg:grid-cols-2">
      <div className="flex flex-col gap-4 p-10">
        <div className="flex justify-start gap-2">
          <span className="flex items-center gap-2 font-medium">
            <img src={pypsaLogo} alt="" className="size-8" />
            PyPSA App
          </span>
        </div>
        <div className="flex flex-1 items-center justify-center">
          <div className="flex w-full max-w-xs flex-col">
            <div className="mb-6 flex flex-col items-center gap-2 text-center">
              <h1 className="text-2xl font-bold tracking-normal text-balance">{title}</h1>
              {description && (
                <p className="text-sm text-balance text-muted-foreground">{description}</p>
              )}
            </div>
            <AuthForm>{children}</AuthForm>
          </div>
        </div>
      </div>
      <AuthPanel />
    </div>
  )
}
