/**
 * The assistant's endpoint connection, its curated model table and the tier-to-model
 * map. Mounted in Admin > Models and, in local mode only, in Settings, so the
 * connection form renders card-free.
 */
import { Fragment, useMemo, useRef, useState } from "react"
import { ChevronRight, Loader2, Plus, RefreshCw } from "lucide-react"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Item } from "@/components/ui/item"
import { Separator } from "@/components/ui/separator"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { FieldDescription, FieldError } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { PasswordInput } from "@/components/password-input"
import { SearchInput } from "@/components/list-controls"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type {
  AgentConnectionTestRequest,
  AgentConnectionTestResult,
  AgentLLMSettingsUpdate,
  AgentModelEntry,
  SettingField,
} from "@/lib/api/types"
import {
  showApiError,
  useInstanceSettings,
  useAgentModels,
  useTestAgentConnection,
  useUpdateAgentModel,
  useSaveAgentConnection,
  useRefreshAgentModels,
  useIsRefreshingAgentModels,
  useWriteSetting,
} from "@/lib/api/queries"
import { ApiError } from "@/lib/api/errors"
import { LockedHint } from "@/features/instance-settings"
import { compactTokens, formatRelative, formatRelativeShort } from "@/lib/format"
import { NoPriceBadge } from "./NoPriceBadge"
import { splitModelId } from "@/lib/model-names"
import { cn } from "@/lib/utils"

/** A blank input clears the base URL override, so it goes to the server as null. */
const orNull = (value: string) => (value.trim() === "" ? null : value.trim())

/** The one-line outcome of a connection test, plain text. */
function testLine(r: AgentConnectionTestResult): string {
  switch (r.outcome) {
    case "ok": {
      const n = r.model_count ?? 0
      return `Reachable · ${n} ${n === 1 ? "model" : "models"} listed`
    }
    case "unreachable":
      return `Unreachable: ${r.message ?? "no response"}`
    case "key_rejected":
      return `Key rejected (${r.status_code ?? "?"}): ${r.message ?? "no detail"}`
  }
}

/** The refused field and the sentence, without the `<name>: ` the server puts in front of it. */
function refusalOf({ detail, message }: ApiError): { base?: string; key?: string } {
  const [, name, sentence] = /^agent\.llm_(base_url|api_key): (.*)$/s.exec(detail) ?? []
  return name === "api_key" ? { key: sentence } : { base: sentence ?? message }
}

/** Whether two URLs are one address to the server, which keeps the saved key for it. */
const isSameUrl = (a: string, b: string) =>
  a.trim().replace(/\/+$/, "") === b.trim().replace(/\/+$/, "")

const isLocked = (field: SettingField | undefined) =>
  !!field && (field.locked || field.editable === "boot")

function ConnectionForm() {
  const { data } = useInstanceSettings()
  const save = useSaveAgentConnection()
  const [baseUrl, setBaseUrl] = useState<string | null>(null)
  const [apiKey, setApiKey] = useState("")
  const [errors, setErrors] = useState<{ base?: string; key?: string }>({})
  const test = useTestAgentConnection()
  const [result, setResult] = useState<AgentConnectionTestResult | null>(null)

  const baseField = data?.fields.find((f) => f.name === "agent.llm_base_url")
  const keyField = data?.fields.find((f) => f.name === "agent.llm_api_key")
  const baseLocked = isLocked(baseField)
  const keyLocked = isLocked(keyField)

  const resolvedBaseUrl = typeof baseField?.value === "string" ? baseField.value : ""
  const shownBaseUrl = baseUrl ?? resolvedBaseUrl
  const baseChanged = !baseLocked && shownBaseUrl !== resolvedBaseUrl
  const keyChanged = !keyLocked && apiKey.trim() !== ""
  const changed = !!data && (baseChanged || keyChanged)

  const keySaved = !!keyField?.is_set
  const keyLost =
    keySaved &&
    baseChanged &&
    !keyChanged &&
    !isSameUrl(orNull(shownBaseUrl) ?? String(baseField?.default ?? ""), resolvedBaseUrl)

  const runSave = () => {
    setErrors({})
    setResult(null)
    // A test still running would overwrite the save's result line.
    test.reset()
    const body: AgentLLMSettingsUpdate = {}
    if (baseChanged) body.base_url = orNull(shownBaseUrl)
    // A blank key is left out, so it never clears the saved one by itself.
    if (keyChanged) body.api_key = apiKey.trim()
    save.mutate(body, {
      onSuccess: (saved) => {
        // The save takes seconds, so what was typed meanwhile stays.
        setApiKey((now) => (now === apiKey ? "" : now))
        setBaseUrl((now) => (now === baseUrl ? null : now))
        setResult(saved.test)
      },
      onError: (e) => {
        if (e instanceof ApiError && e.status === 422) setErrors(refusalOf(e))
      },
    })
  }

  const runTest = () => {
    setResult(null)
    const body: AgentConnectionTestRequest = { base_url: shownBaseUrl.trim() }
    if (apiKey.trim() !== "") body.api_key = apiKey.trim()
    test.mutate(body, { onSuccess: setResult })
  }

  return (
    <div className="flex max-w-sm flex-col gap-4">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="agent-base-url">Base URL</Label>
        <div className="flex items-center gap-2">
          <Input
            id="agent-base-url"
            value={shownBaseUrl}
            disabled={baseLocked}
            aria-invalid={errors.base ? true : undefined}
            onChange={(e) => {
              setBaseUrl(e.target.value)
              setErrors((prev) => ({ ...prev, base: undefined }))
              setResult(null)
              test.reset()
            }}
            placeholder="https://openrouter.ai/api/v1"
          />
          {baseField && baseLocked && <LockedHint field={baseField} />}
        </div>
        {errors.base && <FieldError className="text-xs">{errors.base}</FieldError>}
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="agent-api-key">API key</Label>
        <div className="flex items-center gap-2">
          <PasswordInput
            id="agent-api-key"
            value={apiKey}
            onChange={(value) => {
              setApiKey(value)
              setErrors((prev) => ({ ...prev, key: undefined }))
              setResult(null)
              test.reset()
            }}
            disabled={keyLocked}
            aria-invalid={errors.key ? true : undefined}
            aria-describedby={keyLost ? "agent-api-key-hint" : undefined}
            autoComplete="new-password"
            placeholder={keySaved && !keyLost ? "Saved" : "sk-…"}
          />
          {keyField && keyLocked && <LockedHint field={keyField} />}
        </div>
        {keyLost && (
          <FieldDescription id="agent-api-key-hint" className="text-xs">
            The saved key belongs to the saved URL. Saving clears it, so enter the key for this one.
          </FieldDescription>
        )}
        {errors.key && <FieldError className="text-xs">{errors.key}</FieldError>}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          onClick={runTest}
          disabled={shownBaseUrl.trim() === "" || test.isPending}
        >
          {test.isPending && <Loader2 className="size-4 animate-spin" />}
          Test connection
        </Button>
        <Button onClick={runSave} disabled={!changed || save.isPending}>
          {save.isPending && <Loader2 className="size-4 animate-spin" />}
          Save
        </Button>
        {result && (
          <p
            role="status"
            className={cn(
              "text-xs",
              result.outcome === "ok" ? "text-muted-foreground" : "text-warning",
            )}
          >
            {testLine(result)}
          </p>
        )}
      </div>
    </div>
  )
}

/** `""` (unlabelled) first, the rest alphabetically. */
function comparePrefixes(a: string, b: string): number {
  if (a === b) return 0
  if (a === "") return -1
  if (b === "") return 1
  return a.localeCompare(b)
}

/** Enables a model id the endpoint's list may not carry. */
function AddModelField() {
  const add = useUpdateAgentModel()
  const [id, setId] = useState("")
  const trimmed = id.trim()

  const submit = () => {
    if (trimmed === "") return
    add.mutate({ id: trimmed, enabled: true }, { onSuccess: () => setId("") })
  }

  return (
    <form
      className="flex flex-col gap-1.5"
      onSubmit={(e) => {
        e.preventDefault()
        submit()
      }}
    >
      <Label htmlFor="agent-add-model">Add model id</Label>
      <div className="flex items-center gap-2">
        <Input
          id="agent-add-model"
          className="max-w-60"
          value={id}
          onChange={(e) => setId(e.target.value)}
          placeholder="gpt-4o-mini"
          aria-describedby="agent-add-model-description"
        />
        <Button type="submit" variant="outline" disabled={trimmed === "" || add.isPending}>
          {add.isPending ? (
            <Loader2 className="size-4 animate-spin" />
          ) : (
            <Plus className="size-4" />
          )}
          Enable model
        </Button>
      </div>
      <FieldDescription id="agent-add-model-description">
        For a model the endpoint serves without listing it.
      </FieldDescription>
    </form>
  )
}

function ModelRow({ model }: { model: AgentModelEntry }) {
  const update = useUpdateAgentModel()

  return (
    <Item variant="row" size="xs" className="flex-nowrap gap-3 rounded-none py-1.5">
      <Switch
        checked={model.enabled}
        onCheckedChange={(checked) => update.mutate({ id: model.id, enabled: checked })}
        aria-label={`${model.enabled ? "Disable" : "Enable"} ${model.id}`}
      />
      <div className="flex min-w-0 flex-1 items-baseline gap-2 max-md:min-w-28">
        <span className="min-w-0 truncate font-mono text-xs font-medium" title={model.id}>
          {model.id}
        </span>
        {model.probe_status === "refused" && model.probe_message && (
          <span className="min-w-0 truncate text-xs text-destructive" title={model.probe_message}>
            {model.probe_message}
          </span>
        )}
      </div>
      <div className="flex items-center gap-3 text-xs text-muted-foreground md:shrink-0">
        <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-1">
          <NoPriceBadge priced={model.priced} />
          {model.probe_status === "ok" && <Badge variant="success">Verified</Badge>}
          {model.probe_status === "refused" && <Badge variant="destructive">Refused</Badge>}
          {!model.available && (
            <Tooltip>
              <TooltipTrigger render={<span />}>
                <Badge variant="secondary">Unlisted</Badge>
              </TooltipTrigger>
              <TooltipContent>
                Not in the endpoint's model list, offered to the assistant anyway
              </TooltipContent>
            </Tooltip>
          )}
        </div>
        <span className="w-10 text-right tabular-nums">
          {model.context_length !== null ? compactTokens(model.context_length) : "–"}
        </span>
        <span className="w-28 truncate text-right whitespace-nowrap max-md:hidden">
          {model.probe_checked_at ? `checked ${formatRelativeShort(model.probe_checked_at)}` : ""}
        </span>
      </div>
    </Item>
  )
}

function GroupSection({
  prefix,
  models,
  open,
  onOpenChange,
}: {
  prefix: string
  models: AgentModelEntry[]
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const enabledCount = models.filter((m) => m.enabled).length
  return (
    <Collapsible open={open} onOpenChange={onOpenChange}>
      <CollapsibleTrigger
        render={
          <Item
            variant="muted"
            size="xs"
            render={<button type="button" />}
            className="flex-nowrap justify-between rounded-none py-1.5 text-left text-xs font-medium text-muted-foreground"
          />
        }
      >
        <span className="flex min-w-0 items-center gap-1.5">
          <ChevronRight
            className={cn("size-3.5 shrink-0 transition-transform", open && "rotate-90")}
          />
          <span className="truncate">{prefix || "Other"}</span>
        </span>
        <span className="shrink-0">{enabledCount} enabled</span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        {models.map((model) => (
          <Fragment key={model.id}>
            <Separator />
            <ModelRow model={model} />
          </Fragment>
        ))}
      </CollapsibleContent>
    </Collapsible>
  )
}

const TIERS = [
  { tier: "fast", label: "Fast" },
  { tier: "standard", label: "Standard" },
  { tier: "frontier", label: "Frontier" },
] as const

type TierName = (typeof TIERS)[number]["tier"]

/** The select value for a tier with no model, since an empty string cannot be an item value. */
const UNMAPPED = "__unmapped__"

/** Maps each tier onto an enabled model, writing the whole map on every change. */
function TierMap({ models }: { models: AgentModelEntry[] }) {
  const { data } = useInstanceSettings()
  const write = useWriteSetting()
  const field = data?.fields.find((f) => f.name === "agent.model_tiers")
  const locked = isLocked(field)
  const current: Partial<Record<TierName, string>> =
    field?.value && typeof field.value === "object" ? (field.value as never) : {}
  const enabled = models.filter((m) => m.enabled).map((m) => m.id)

  const choose = async (tier: TierName, id: string | null) => {
    const next = { ...current }
    if (id === null) delete next[tier]
    else next[tier] = id
    try {
      await write.mutateAsync({ name: "agent.model_tiers", value: next })
    } catch (e) {
      if (e instanceof ApiError && e.status === 422) showApiError(e)
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <div>
        <h2 className="text-section">Model tiers</h2>
        <FieldDescription>
          Each step of the assistant runs on the model its tier maps to. An unmapped tier uses the
          first model in the catalogue.
        </FieldDescription>
      </div>
      <div className="grid gap-3 md:grid-cols-3">
        {TIERS.map(({ tier, label }) => {
          const value = current[tier] ?? UNMAPPED
          const ids = value === UNMAPPED || enabled.includes(value) ? enabled : [...enabled, value]
          return (
            <div key={tier} className="flex min-w-0 flex-col gap-1.5">
              <Label>{label}</Label>
              <Select
                value={value}
                onValueChange={(v) => v && void choose(tier, v === UNMAPPED ? null : v)}
                items={[
                  { value: UNMAPPED, label: "First catalogue model" },
                  ...ids.map((id) => ({ value: id, label: id })),
                ]}
                disabled={!field || locked || write.isPending}
              >
                <SelectTrigger
                  aria-label={label}
                  className={cn(
                    "w-full",
                    value === UNMAPPED ? "text-muted-foreground" : "font-mono text-xs",
                  )}
                >
                  <SelectValue className="truncate" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={UNMAPPED} className="text-muted-foreground">
                    First catalogue model
                  </SelectItem>
                  {ids.map((id) => (
                    <SelectItem key={id} value={id} className="font-mono text-xs">
                      {id}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )
        })}
      </div>
    </div>
  )
}

export function AgentModelsPanel() {
  const { data, isPending, isFetching } = useAgentModels()
  const refresh = useRefreshAgentModels()
  const refreshing = useIsRefreshingAgentModels() || isFetching
  const [search, setSearch] = useState("")
  const [enabledOnly, setEnabledOnly] = useState(false)
  const [openOverrides, setOpenOverrides] = useState<Record<string, boolean>>({})

  const models = useMemo(() => data?.models ?? [], [data])
  const searching = search.trim() !== ""
  const refusal = data?.bootstrap_refusal
  const noneEnabled = !isPending && !models.some((m) => m.enabled)

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return models.filter(
      (m) => (!enabledOnly || m.enabled) && (q === "" || m.id.toLowerCase().includes(q)),
    )
  }, [models, search, enabledOnly])

  const groups = useMemo(() => {
    const byPrefix = new Map<string, AgentModelEntry[]>()
    for (const m of filtered) {
      const { prefix } = splitModelId(m.id)
      const group = byPrefix.get(prefix)
      if (group) group.push(m)
      else byPrefix.set(prefix, [m])
    }
    return [...byPrefix.entries()].sort((a, b) => comparePrefixes(a[0], b[0]))
  }, [filtered])

  // A group defaults open the first time its data is seen holding an enabled
  // model, taken once from the first load and never recomputed on a later
  // refetch, so disabling a group's last enabled model doesn't collapse it
  // out from under the admin, and filtering never resets a manually
  // collapsed or expanded group either.
  const defaultOpenRef = useRef<Map<string, boolean> | null>(null)
  if (defaultOpenRef.current === null && data) {
    const hasEnabled = new Map<string, boolean>()
    for (const m of data.models) {
      const { prefix } = splitModelId(m.id)
      if (m.enabled) hasEnabled.set(prefix, true)
    }
    defaultOpenRef.current = hasEnabled
  }
  const defaultOpen = defaultOpenRef.current ?? new Map<string, boolean>()

  const onRefresh = () => refresh.mutate(undefined, { onError: showApiError })

  return (
    <div className="flex flex-col gap-8">
      <ConnectionForm />

      {!isPending && <TierMap models={models} />}

      <div className="flex flex-col gap-3">
        {data?.error && (
          <Alert variant="destructive">
            <AlertDescription>{data.error}</AlertDescription>
          </Alert>
        )}

        {noneEnabled && refusal && (
          <Alert variant="destructive">
            <AlertTitle>No model enabled yet</AlertTitle>
            <AlertDescription>
              The provider refused the first model it listed: {refusal.message} (checked{" "}
              {formatRelative(refusal.checked_at)}). Enable a model id below.
            </AlertDescription>
          </Alert>
        )}

        {!isPending && (
          <Card variant="list">
            <div className="flex items-center gap-2 p-2.5">
              <SearchInput
                className="min-w-0 flex-1"
                inputClassName="h-7"
                value={search}
                onChange={setSearch}
                placeholder="Search models"
                aria-label="Search models"
              />
              <ToggleGroup
                variant="segmented"
                size="sm"
                spacing={0}
                aria-label="Show models"
                value={[enabledOnly ? "enabled" : "all"]}
                onValueChange={(v) => v[0] && setEnabledOnly(v[0] === "enabled")}
              >
                <ToggleGroupItem value="all">All</ToggleGroupItem>
                <ToggleGroupItem value="enabled">Enabled</ToggleGroupItem>
              </ToggleGroup>
              <Button variant="outline" size="sm" onClick={onRefresh} disabled={refreshing}>
                {refreshing ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="size-3.5" />
                )}
                Refresh
              </Button>
            </div>
            {groups.map(([prefix, groupModels]) => (
              <Fragment key={prefix}>
                <Separator />
                <GroupSection
                  prefix={prefix}
                  models={groupModels}
                  open={
                    searching ? true : (openOverrides[prefix] ?? defaultOpen.get(prefix) ?? false)
                  }
                  onOpenChange={(open) => setOpenOverrides((prev) => ({ ...prev, [prefix]: open }))}
                />
              </Fragment>
            ))}
          </Card>
        )}

        <AddModelField />
      </div>
    </div>
  )
}
