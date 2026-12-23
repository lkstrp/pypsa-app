import { createElement, lazy } from "react"
import { FileText, Pencil, Plus, Trash2 } from "lucide-react"
import type { ProjectReportRef } from "@/lib/api/types"
import { createProjectReport, useDocument, useProjectContents } from "@/lib/api/queries"
import { showDialog } from "@/lib/stores/dialogs"
import { useReportRenamers } from "./rename-registry"
import type { RowMenuItem, TabKind } from "@/workspace"

const deleteReport = (projectId: string, r: ProjectReportRef) =>
  showDialog({ kind: "delete-report", projectId, id: r.id, label: r.name })

export type ReportDescriptor = {
  kind: "report"
  reportId: string
  projectId: string
}

export const REPORT_KIND = {
  id: "report",
  segment: "reports",
  isDescriptor: (v): v is ReportDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "report" &&
    typeof (v as { reportId?: unknown }).reportId === "string" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  key: (desc) => desc.reportId,
  encodeId: (desc) => desc.reportId,
  decodeId: (raw, projectId) => {
    const id = raw.endsWith("/") ? raw.slice(0, -1) : raw
    return id && !id.includes("/") ? { kind: "report", reportId: id, projectId } : null
  },
  fields: [],
  sections: [
    {
      id: "document",
      label: "Document",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.DocumentSection }))),
    },
  ],
  defaultSection: () => "document",
  content: lazy(() => import("./ReportTab")),
  inspector: [
    {
      id: "outline",
      label: "Outline",
      component: lazy(() => import("./inspector").then((m) => ({ default: m.OutlineSection }))),
    },
    {
      id: "properties",
      label: "Properties",
      component: lazy(() => import("./inspector").then((m) => ({ default: m.PropertiesSection }))),
    },
    {
      id: "linked",
      label: "Linked",
      component: lazy(() => import("./inspector").then((m) => ({ default: m.LinkedSection }))),
    },
    {
      id: "history",
      label: "History",
      component: lazy(() => import("./inspector").then((m) => ({ default: m.HistorySection }))),
    },
  ],
  actions: (desc, ctx) =>
    ctx.canEdit
      ? [
          {
            id: "rename",
            label: "Rename",
            icon: Pencil,
            run: () => ctx.startRename({ kind: "report", key: desc.reportId, where: "tab" }),
          },
          ...(ctx.item
            ? [
                {
                  id: "delete",
                  label: "Delete",
                  icon: Trash2,
                  destructive: true,
                  run: () => deleteReport(desc.projectId, ctx.item!),
                },
              ]
            : []),
        ]
      : [],
  Icon: FileText,
  useName: (desc) => useDocument(desc.projectId, desc.reportId, { throwOnError: false }).data?.name,
  useRename: (desc) => useReportRenamers((s) => s.renamers[desc.reportId]) ?? null,
  useOwner: (desc) => ({
    projectId: useDocument(desc.projectId, desc.reportId).data?.project_id,
  }),
  references: true,
  explorer: {
    label: "Reports",
    order: 0,
    useList: (projectId) => {
      const { data } = useProjectContents(projectId)
      return { items: data?.reports }
    },
    rowOf: (r, projectId) => ({
      desc: { kind: "report", reportId: r.id, projectId },
      label: r.name,
      icon: createElement(FileText, {
        className: "size-3.5 shrink-0 text-muted-foreground",
      }),
      trailing:
        r.network_paths.length > 0
          ? createElement(
              "span",
              {
                "aria-label": `${r.network_paths.length} networks`,
                className: "text-2xs text-muted-foreground",
              },
              r.network_paths.length,
            )
          : undefined,
    }),
    actions: (r, ctx): RowMenuItem[] =>
      ctx.canEdit
        ? [
            {
              label: "Delete",
              icon: Trash2,
              destructive: true,
              onSelect: () => deleteReport(ctx.projectId, r),
            },
          ]
        : [],
    categoryActions: (ctx): RowMenuItem[] =>
      ctx.canEdit
        ? [
            {
              label: "Create report",
              icon: Plus,
              onSelect: () => {
                void createProjectReport(ctx.queryClient, ctx.projectId).then((report) => {
                  if (report)
                    ctx.open({
                      kind: "report",
                      reportId: report.id,
                      projectId: ctx.projectId,
                    })
                })
              },
            },
          ]
        : [],
  },
} as const satisfies TabKind<ReportDescriptor, string, ProjectReportRef>
