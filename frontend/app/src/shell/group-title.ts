/** The name a group's position on the stage gives it, "Stage" for a lone group. */
export function groupTitles(count: number): string[] {
  if (count <= 1) return ["Stage"]
  if (count === 2) return ["Left", "Right"]
  return ["Left", "Middle", "Right"]
}
