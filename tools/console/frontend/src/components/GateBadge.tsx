/** A batch's gate verdict: the badge, the passing count and any short tiers. */
import { Badge } from "@/components/ui/badge";
import type { components } from "@/lib/api/schema";

type Gate = components["schemas"]["GateResult"];

export function GateBadge({
  gate,
}: {
  gate: Gate;
}) {
  const label = gate.inert ? "Gate inert" : gate.failed ? "Gate failed" : "Gate passed";
  return (
    <span className="flex flex-wrap items-center gap-2">
      <Badge variant={gate.failed ? "destructive" : "outline"}>{label}</Badge>
      {!gate.inert && (
        <span className="text-xs text-muted-foreground">{`${gate.passing}/${gate.cases} passing`}</span>
      )}
      {gate.short && gate.short.length > 0 && (
        <span className="text-xs text-muted-foreground">{`Short: ${gate.short.join(", ")}`}</span>
      )}
    </span>
  );
}
