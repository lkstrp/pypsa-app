import { createElement, lazy, useMemo } from "react"
import { Copy, Layers, Pencil, Plus, Trash2 } from "lucide-react"
import type { MapListItem } from "@/lib/api/types"
import {
  MapConflictError,
  createMap,
  duplicateMap,
  renameMapById,
  showApiError,
  toast,
  useMap,
  useMaps,
} from "@/lib/api/queries"
import { showDialog } from "@/lib/stores/dialogs"
import type { ExplorerCtx, RowMenuItem, TabKind } from "@/workspace"
import { hasDraft, renameDraft, useMapDoc, useMapDocStore } from "./doc"
import { MAP_TAB_FIELDS, MAP_TAB_SCRATCH } from "./fields"

export type MapDescriptor = { kind: "map"; projectId: string; mapId: string }

/** Create "Untitled map", open it and put its tab title into rename. */
const newMap = (ctx: ExplorerCtx) => {
  createMap(ctx.queryClient, ctx.projectId)
    .then((map) => {
      ctx.open({ kind: "map", projectId: ctx.projectId, mapId: map.id })
      ctx.startRename({ kind: "map", key: map.id, where: "tab" })
    })
    .catch(showApiError)
}

const duplicate = (ctx: ExplorerCtx, id: string) => {
  duplicateMap(ctx.queryClient, id).catch(showApiError)
}
const deleteMap = (map: MapListItem) =>
  showDialog({ kind: "delete-map", id: map.id, label: map.name })

export const MAP_KIND = {
  id: "map",
  segment: "maps",
  isDescriptor: (v): v is MapDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "map" &&
    typeof (v as { mapId?: unknown }).mapId === "string" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  key: (desc) => desc.mapId,
  encodeId: (desc) => desc.mapId,
  decodeId: (raw, projectId) => (raw ? { kind: "map", projectId, mapId: raw } : null),
  fields: [],
  sections: [
    {
      id: "layers",
      label: "Layers",
      fields: MAP_TAB_FIELDS,
      scratch: MAP_TAB_SCRATCH,
      component: lazy(() => import("./MapTab")),
    },
  ],
  defaultSection: () => "layers",
  content: lazy(() => import("./MapTab")),
  inspector: [],
  actions: (desc, ctx) =>
    ctx.canEdit
      ? [
          {
            id: "rename",
            label: "Rename",
            icon: Pencil,
            run: () => ctx.startRename({ kind: "map", key: desc.mapId, where: "tab" }),
          },
          {
            id: "duplicate",
            label: "Duplicate",
            icon: Copy,
            run: () => duplicate(ctx, desc.mapId),
          },
          ...(ctx.item
            ? [
                {
                  id: "delete",
                  label: "Delete",
                  icon: Trash2,
                  destructive: true,
                  run: () => deleteMap(ctx.item!),
                },
              ]
            : []),
        ]
      : [],
  Icon: Layers,
  useName: (desc) => {
    const draftName = useMapDocStore((s) => s.drafts[desc.mapId]?.name)
    const served = useMap(desc.mapId, { throwOnError: false }).data?.name
    return draftName ?? served ?? "Map"
  },
  useRename: (desc) => {
    const { editable, rename } = useMapDoc(desc.mapId)
    return editable ? rename : null
  },
  useOwner: (desc) => ({
    projectId: useMap(desc.mapId).data?.project_id,
  }),
  references: false,
  explorer: {
    label: "Maps",
    order: 3,
    useList: (projectId) => {
      const { data } = useMaps(projectId)
      const drafts = useMapDocStore((s) => s.drafts)
      // An open draft's name wins until its save lands.
      const items = useMemo(
        () =>
          data?.map((m) => {
            const name = drafts[m.id]?.name
            return name !== undefined && name !== m.name ? { ...m, name } : m
          }),
        [data, drafts],
      )
      return { items }
    },
    rowOf: (map, projectId) => ({
      desc: { kind: "map", projectId, mapId: map.id },
      label: map.name,
      icon: createElement(Layers, {
        className: "size-3.5 shrink-0 text-muted-foreground",
      }),
    }),
    empty: "No maps yet",
    emptyAction: { label: "Create map", run: newMap },
    actions: (map, ctx): RowMenuItem[] =>
      ctx.canEdit
        ? [
            {
              label: "Rename",
              icon: Pencil,
              onSelect: () => ctx.startRename({ kind: "map", key: map.id, where: "row" }),
            },
            {
              label: "Duplicate",
              icon: Copy,
              onSelect: () => duplicate(ctx, map.id),
            },
            {
              label: "Delete",
              icon: Trash2,
              destructive: true,
              onSelect: () => deleteMap(map),
            },
          ]
        : [],
    categoryActions: (ctx): RowMenuItem[] =>
      ctx.canEdit ? [{ label: "Create map", icon: Plus, onSelect: () => newMap(ctx) }] : [],
    rename: (map, name, ctx) => {
      if (hasDraft(map.id)) {
        renameDraft(ctx.queryClient, map.id, name)
        return
      }
      renameMapById(ctx.queryClient, map.id, name, map.updated_at).catch((error) =>
        error instanceof MapConflictError
          ? toast.error("Someone else changed this map; the rename was not saved")
          : showApiError(error),
      )
    },
  },
} as const satisfies TabKind<MapDescriptor, MapListItem, MapListItem>
