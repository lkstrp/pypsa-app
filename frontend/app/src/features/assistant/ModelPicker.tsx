/**
 * The composer's model picker: a plain label for one model, a searchable picker for more.
 * `onChange` gets the raw model string, so the caller maps the default to null.
 */
import { useState } from "react"
import { Check, ChevronsUpDown } from "lucide-react"
import { Link } from "react-router"
import { Button } from "@/components/ui/button"
import { buttonVariants } from "@/components/ui/button-variants"
import {
  Command,
  CommandEmpty,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Separator } from "@/components/ui/separator"
import { commandScore } from "@/lib/command-score"
import { modelsTarget, shortNames, splitModelId } from "@/lib/model-names"
import { cn } from "@/lib/utils"
import { useAuth } from "@/lib/stores/auth"
import { openSettings } from "@/lib/stores/dialogs"

const footerClass = cn(
  buttonVariants({ variant: "muted", size: "xs" }),
  "h-8 w-full justify-start rounded-none px-3",
)

/** cmdk-style ranking over the full id plus its short name, matching the palette's own filter. */
function filterModels(
  ids: readonly string[],
  names: Record<string, string>,
  query: string,
): string[] {
  const q = query.trim()
  if (!q) return [...ids]
  return ids
    .map((id) => ({ id, score: commandScore(id, q, [names[id]]) }))
    .filter(({ score }) => score > 0)
    .sort((a, b) => b.score - a.score)
    .map(({ id }) => id)
}

export function ModelPicker({
  value,
  onChange,
  className,
}: {
  value: string | null | undefined
  onChange: (model: string) => void
  className?: string
}) {
  const { agentModels, modelManagement } = useAuth()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")

  if (!value) return null

  const names = shortNames(agentModels)
  const label = names[value] ?? value

  if (agentModels.length < 2) {
    return (
      <span
        title={value}
        className={cn("flex items-center gap-0.5 px-2 text-xs text-muted-foreground", className)}
      >
        {label}
        <ChevronsUpDown className="size-3" aria-hidden="true" />
      </span>
    )
  }

  const target = modelManagement ? modelsTarget(modelManagement) : null
  const filtered = filterModels(agentModels, names, query)

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (!next) setQuery("")
      }}
    >
      <PopoverTrigger
        title={value}
        render={<Button variant="muted" size="xs" className={cn("max-w-40", className)} />}
      >
        <span className="truncate">{label}</span>
        <ChevronsUpDown />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-64 gap-0 p-0">
        <Command items={filtered} value={query} onValueChange={setQuery}>
          <CommandInput placeholder="Search models…" />
          <CommandList>
            <CommandEmpty>No models found.</CommandEmpty>
            {filtered.map((id) => {
              const { prefix } = splitModelId(id)
              const isDefault = id === agentModels[0]
              return (
                <CommandItem
                  key={id}
                  value={id}
                  aria-current={id === value ? "true" : undefined}
                  onClick={() => {
                    onChange(id)
                    setOpen(false)
                    setQuery("")
                  }}
                >
                  <div className="flex min-w-0 flex-1 flex-col">
                    <span className="flex min-w-0 items-baseline gap-1.5">
                      <span className="truncate">{names[id]}</span>
                      {isDefault && (
                        <span className="shrink-0 text-xs text-muted-foreground">default</span>
                      )}
                    </span>
                    {prefix && (
                      <span className="truncate text-xs text-muted-foreground">{prefix}</span>
                    )}
                  </div>
                  {id === value && <Check className="size-4 shrink-0" aria-label="Current model" />}
                </CommandItem>
              )
            })}
          </CommandList>
        </Command>
        {target && <Separator />}
        {target &&
          (target.kind === "dialog" ? (
            <button
              type="button"
              onClick={() => {
                setOpen(false)
                openSettings(target.section)
              }}
              className={footerClass}
            >
              Manage models…
            </button>
          ) : (
            <Link to={target.to} onClick={() => setOpen(false)} className={footerClass}>
              Manage models…
            </Link>
          ))}
      </PopoverContent>
    </Popover>
  )
}
