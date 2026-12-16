/** The report's environment block, read from global sources only so the dialog need not sit inside a map. */
import { webgl2Available, webglRenderer } from "@/components/map/webgl"
import { useMapDocStore } from "@/features/map"
import type { FeedbackReport } from "@/lib/api/types"
import { useThemeStore } from "@/lib/theme"
import { activeSlice, descOf, focusedRef, useLayoutStore } from "@/workspace"
import { camera } from "@/workspace/field-codecs"
import { refKey } from "@/workspace/layout/model"

type FeedbackEnvironment = NonNullable<NonNullable<FeedbackReport["diagnostics"]>["environment"]>

const MAX_LAYERS = 50

/** Ids, camera and layer kinds only, never project, map or layer names. The network id is its path, so it usually carries the file name. */
export function collectEnvironment(recentRoutes: string[]): FeedbackEnvironment {
  const layout = useLayoutStore.getState()
  const ref = focusedRef(layout)
  const desc = ref && layout.activeProjectId ? descOf(ref, layout.activeProjectId) : null
  let networkId: string | null = null
  let map: FeedbackEnvironment["map"] = null
  if (desc?.kind === "network") networkId = desc.path
  if (ref && desc?.kind === "map") {
    const draft = useMapDocStore.getState().drafts[desc.mapId]
    const fields = activeSlice(layout)?.viewState[refKey(ref)]?.fields
    // An empty map that was never fitted publishes no camera, yet it is still an open map.
    const cam = camera.parse(fields?.cam ?? "") ?? draft?.spec.camera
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
    project_id: layout.activeProjectId,
    network_id: networkId,
    map,
    recent_routes: recentRoutes,
  }
}
