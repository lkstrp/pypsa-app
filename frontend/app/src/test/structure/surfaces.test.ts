import { readdirSync, readFileSync } from "node:fs"
import { dirname, join, relative, sep } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..", "..")

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = join(dir, e.name)
    return e.isDirectory() ? walk(full) : [full]
  })
}

const BG =
  /^bg-(background|card|popover|ground|chrome|editor|canvas|muted|accent|secondary|surface-low|sidebar|list-item-hover|row-hover|row-hover-canvas)(\/\S+)?$/
const SHADOW = /^shadow-(?!none$)\S+$|^shadow$/
const ROUNDED = /^rounded(-(?!full$|none$)\S+)?$/
const BORDER = /^border(-[tblrxy])?$/

function isSurfaceClass(cls: string): boolean {
  const base = cls.slice(cls.lastIndexOf(":") + 1).replace(/^!/, "")
  return (
    BG.test(base) ||
    SHADOW.test(base) ||
    ROUNDED.test(base) ||
    BORDER.test(base) ||
    base === "ring-1"
  )
}

/** String literal contents of a source, comments skipped. A quote left open at a line end is dropped. */
export function stringLiterals(text: string): string[] {
  const out: string[] = []
  let i = 0
  while (i < text.length) {
    const c = text[i]
    if (c === "/" && text[i + 1] === "/") {
      while (i < text.length && text[i] !== "\n") i++
    } else if (c === "/" && text[i + 1] === "*") {
      const end = text.indexOf("*/", i + 2)
      i = end < 0 ? text.length : end + 2
    } else if (c === '"' || c === "'" || c === "`") {
      let j = i + 1
      while (j < text.length && text[j] !== c && (c === "`" || text[j] !== "\n")) {
        j += text[j] === "\\" ? 2 : 1
      }
      if (text[j] === c) out.push(text.slice(i + 1, j))
      i = text[j] === c ? j + 1 : i + 1
    } else i++
  }
  return out
}

/** Surface classes (background, shadow, radius, border, ring) a screen styles outside ui/. */
export function surfaceViolations(rel: string, text: string): string[] {
  if (!/\.tsx?$/.test(rel) || /\.test\.[^/]+$/.test(rel)) return []
  if (/^(components\/ui|lib|test)\//.test(rel)) return []
  return stringLiterals(text)
    .flatMap((s) => s.split(/[\s"'{}]+/))
    .filter(isSurfaceClass)
}

/** Sources with a surface class that are not listed. */
export function unlistedSurfaces(files: Record<string, string>, allowed: string[]): string[] {
  return Object.entries(files)
    .filter(([rel, text]) => surfaceViolations(rel, text).length > 0 && !allowed.includes(rel))
    .map(([rel]) => rel)
}

/** Listed files that no longer style a surface. */
export function staleSurfaces(files: Record<string, string>, allowed: string[]): string[] {
  return allowed.filter((rel) => surfaceViolations(rel, files[rel] ?? "").length === 0)
}

/** Files that still style surfaces outside ui/. Phases 2 to 4 empty the groups. */
const SURFACE_DEBT: string[] = [
  // Phase 2: shell, workspace and stage.
  "App.tsx",
  "shell/AppShell.tsx",
  "shell/CommandPalette.tsx",
  "shell/Flyout.tsx",
  "shell/LayoutMiniMap.tsx",
  "shell/OnStage.tsx",
  "shell/ProjectSwitcher.tsx",
  "shell/TitleBar.tsx",
  "workspace/SectionBar.tsx",
  "workspace/Toolbar.tsx",
  "workspace/WorkspaceFrame.tsx",
  "workspace/references/ReferenceChip.tsx",
  "workspace/stage/LayoutReadyChip.tsx",
  "workspace/stage/Pane.tsx",
  "workspace/stage/PaneBody.tsx",
  "workspace/stage/Pill.tsx",
  "workspace/stage/Stage.tsx",
  // Phase 3: assistant.
  "features/assistant/AskCards.tsx",
  "features/assistant/AssistantColumn.tsx",
  "features/assistant/ChatHistoryPopover.tsx",
  "features/assistant/ModelPicker.tsx",
  "features/assistant/MonitorCard.tsx",
  "features/assistant/NewProjectColumn.tsx",
  "features/assistant/PromptInput.tsx",
  "features/assistant/ToolsUsed.tsx",
  "features/assistant/TopicTiles.tsx",
  // Phase 4: global pages under features and shared non-ui components.
  "components/ComponentValue.tsx",
  "components/ConfirmDialog.tsx",
  "components/DialogBody.tsx",
  "components/MonitorChip.tsx",
  "components/embed-card.tsx",
  "components/list-controls.tsx",
  "components/list-rows.tsx",
  "components/rename-input.tsx",
  "components/skeletons.tsx",
  "features/admin/AgentModelsPanel.tsx",
  "features/admin/BackendAllowlistDialog.tsx",
  "features/auth/AuthLayout.tsx",
  "features/boards/BoardFigure.tsx",
  "features/feedback/FeedbackDialog.tsx",
  "features/feedback/RegionSelector.tsx",
  "features/feedback/WhatsSent.tsx",
  "features/instance-settings/InstanceSettings.tsx",
  "features/instance-settings/SettingControl.tsx",
  "features/library/LibraryPanel.tsx",
  "features/networks/tables/TablesView.tsx",
  "features/projects/FileChooser.tsx",
  "features/projects/PathBar.tsx",
  "features/projects/dialogs.tsx",
  "features/runs/detail/ConfigDeviations.tsx",
  "features/runs/detail/DataCard.tsx",
  "features/runs/detail/ExecutionTimeline.tsx",
  "features/runs/detail/ExecutionToolbar.tsx",
  "features/runs/detail/JobPeek.tsx",
  "features/runs/detail/JobSheet.tsx",
  "features/runs/detail/LogPanel.tsx",
  "features/usage/UsageLegend.tsx",
  // Renderer contents (map, charts, report documents), outside phases 2 to 4: #1410, #1513, #1391.
  "components/map/ColormapBar.tsx",
  "components/map/shells.tsx",
  "features/charts/ChartPill.tsx",
  "features/charts/ChartView.tsx",
  "features/charts/compilers/bar.ts",
  "features/charts/compilers/facets.ts",
  "features/charts/compilers/maps.ts",
  "features/charts/compilers/tooltip.ts",
  "features/map/EmptyMap.tsx",
  "features/map/HoverBody.tsx",
  "features/map/LayerRow.tsx",
  "features/map/LayerSheet.tsx",
  "features/map/LegendBody.tsx",
  "features/map/LegendCard.tsx",
  "features/map/MapTab.tsx",
  "features/map/MapTools.tsx",
  "features/map/clock/TimeStrip.tsx",
  "features/map/layers/network/Controls.tsx",
  "features/map/layers/network/inspector.tsx",
  "features/map/layers/network/legend-card.tsx",
  "features/map/layers/network/picker.tsx",
  "features/networks/map/NetworkPreview.tsx",
  "features/reports/AtMenu.tsx",
  "features/reports/ChartNodeView.tsx",
  "features/reports/EntityRefNodeView.tsx",
  "features/reports/OpaqueBlockView.tsx",
  "features/reports/OpaqueInlineView.tsx",
  "features/reports/ReportEditor.tsx",
  "features/reports/SlashMenu.tsx",
]

const sourceTexts = Object.fromEntries(
  walk(SRC)
    .map((file) => relative(SRC, file).split(sep).join("/"))
    .filter((rel) => /\.tsx?$/.test(rel))
    .map((rel) => [rel, readFileSync(join(SRC, rel), "utf8")]),
)

describe("surface rule", () => {
  it("styles surfaces only in ui/ and the listed files, and every listed file does", () => {
    expect(unlistedSurfaces(sourceTexts, SURFACE_DEBT)).toEqual([])
    expect(staleSurfaces(sourceTexts, SURFACE_DEBT)).toEqual([])
  })

  describe("helpers", () => {
    it("flags surface classes with variants and opacity, and passes the rest", () => {
      const v = (t: string) => surfaceViolations("features/x/A.tsx", t)
      expect(v(`<div className="flex bg-card/50 hover:bg-accent" />`)).toEqual([
        "bg-card/50",
        "hover:bg-accent",
      ])
      expect(v(`cn("shadow-sm rounded-md border border-t ring-1")`)).toHaveLength(5)
      expect(v(`cn("flex gap-2 bg-success rounded-full rounded-none shadow-none")`)).toEqual([])
      expect(
        v(`cn("border-2 border-dashed ring-2 text-muted-foreground bg-muted-foreground")`),
      ).toEqual([])
      expect(v(`// "bg-card" in a comment\nconst a = 1`)).toEqual([])
      expect(v("<div className={`flex ${on ? \"bg-accent\" : 'hover:bg-card'}`} />")).toEqual([
        "bg-accent",
        "hover:bg-card",
      ])
    })

    it("skips ui/, lib/, test/ and test files", () => {
      const t = `"bg-card border"`
      expect(surfaceViolations("components/ui/card.tsx", t)).toEqual([])
      expect(surfaceViolations("lib/x.ts", t)).toEqual([])
      expect(surfaceViolations("test/x.tsx", t)).toEqual([])
      expect(surfaceViolations("features/x/A.test.tsx", t)).toEqual([])
      expect(surfaceViolations("components/Card.tsx", t)).toHaveLength(2)
    })

    it("flags an unlisted violation and a listed file without one", () => {
      const files = {
        "features/x/A.tsx": `"border"`,
        "features/x/B.tsx": `"flex"`,
      }
      expect(unlistedSurfaces(files, [])).toEqual(["features/x/A.tsx"])
      expect(unlistedSurfaces(files, ["features/x/A.tsx"])).toEqual([])
      expect(staleSurfaces(files, ["features/x/B.tsx"])).toEqual(["features/x/B.tsx"])
    })
  })
})
