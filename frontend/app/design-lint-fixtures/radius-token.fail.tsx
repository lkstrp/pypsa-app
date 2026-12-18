// Expect: design/banned-classes
// The named radius tokens belong to ui/, a screen composes a component.
export function RadiusToken() {
  return <div className="rounded-(--radius-surface)" />
}
