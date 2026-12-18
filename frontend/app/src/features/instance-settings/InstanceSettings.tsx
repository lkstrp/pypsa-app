import { useState } from "react"
import { TriangleAlert } from "lucide-react"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { InstanceSettingsSkeleton } from "@/components/skeletons"
import { useInstanceSettings } from "@/lib/api/queries"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { SettingRow } from "./SettingRow"

/** Every instance setting in scope: a category rail and one form per category. */
export function InstanceSettings() {
  const { data } = useInstanceSettings()
  const [picked, setPicked] = useState<string | null>(null)
  const isMobile = useIsMobile()
  if (!data) return <InstanceSettingsSkeleton />

  const category = picked ?? data.categories[0]
  const pending = data.fields.filter((f) => f.pending_restart)

  return (
    <div className="flex flex-col gap-4">
      {pending.length > 0 && (
        <Alert variant="warning">
          <TriangleAlert />
          <AlertDescription>
            Restart to apply {pending.map((f) => f.label).join(", ")}
          </AlertDescription>
        </Alert>
      )}
      <div className="flex min-w-0 flex-col gap-4 md:flex-row md:gap-4.5">
        <Tabs
          value={category}
          onValueChange={(v) => setPicked(String(v))}
          orientation={isMobile ? "horizontal" : "vertical"}
          className="min-w-0 md:w-28 md:shrink-0"
        >
          {/* Below md the rail is a scrolling row; its padding leaves room for the focus ring. */}
          <TabsList
            variant="pill"
            aria-label="Setting categories"
            className="max-md:-m-1 max-md:w-auto max-md:justify-start max-md:overflow-x-auto max-md:p-1 md:items-stretch md:gap-0.5"
          >
            {data.categories.map((name) => (
              <TabsTrigger key={name} value={name} className="max-md:min-h-11 md:justify-start">
                {name}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <form
          className="flex min-w-0 flex-1 flex-col divide-y"
          onSubmit={(e) => e.preventDefault()}
        >
          {data.fields
            .filter((f) => f.category === category)
            .map((f) => (
              <SettingRow key={f.name} field={f} />
            ))}
        </form>
      </div>
    </div>
  )
}
