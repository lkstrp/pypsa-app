/** The report's environment block, read from global sources only so the dialog need not sit inside a map. */
import { webgl2Available, webglRenderer } from "@/components/map/webgl"
import { useMapDocStore } from "@/features/map"
import type { FeedbackReport } from "@/lib/api/types"
import { useThemeStore } from "@/lib/theme"
import { activeEntry, focusedGroup, useTabStore } from "@/workspace"
import { camera } from "@/workspace/field-codecs"

type FeedbackEnvironment = NonNullable<NonNullable<FeedbackReport["diagnostics"]>["environment"]>

const MAX_LAYERS = 50

/** Ids, camera and layer kinds only, never project, map or layer names. The network id is its path, so it usually carries the file name. */
export function collectEnvironment(recentRoutes: string[]): FeedbackEnvironment {
  const tabs = useTabStore.getState()
  const entry = activeEntry(focusedGroup(tabs))
  let networkId: string | null = null
  let map: FeedbackEnvironment["map"] = null
  if (entry?.desc.kind === "network") networkId = entry.desc.path
  if (entry?.desc.kind === "map") {
    const draft = useMapDocStore.getState().drafts[entry.desc.mapId]
    // An empty map that was never fitted publishes no camera, yet it is still an open map.
    const cam = camera.parse(entry.state.fields.cam ?? "") ?? draft?.spec.camera
    map = {
      center: cam ? [cam.center[0], cam.center[1]] : null,
      zoom: cam?.zoom ?? null,
      layers: (draft?.spec.layers ?? [])
        .slice(0, MAX_LAYERS)
        .map(({ id, type, visible }) => ({ id, type, visible })),
    }
  }
  return {
    viewport: {
      width: window.innerWidth,
      height: window.innerHeight,
      device_pixel_ratio: window.devicePixelRatio,
    },
    webgl: { webgl2: webgl2Available(), renderer: webglRenderer() },
    theme: useThemeStore.getState().isDark ? "dark" : "light",
    project_id: tabs.activeProjectId,
    network_id: networkId,
    map,
    recent_routes: recentRoutes,
  }
}
