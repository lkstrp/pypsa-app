import { renderHook } from "@testing-library/react"
import { MemoryRouter } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { useLayoutStore } from "@/workspace"
import { usePageScope } from "./scope"

beforeEach(() => useLayoutStore.setState({ activeProjectId: null }))

const scopeAt = (path: string) =>
  renderHook(() => usePageScope(), {
    wrapper: ({ children }) => <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>,
  }).result.current

describe("usePageScope", () => {
  it("is the project on a project route", () => {
    useLayoutStore.setState({ activeProjectId: "A" })
    expect(scopeAt("/projects/A")).toEqual({ kind: "project", projectId: "A" })
  })

  it("is the project before the workspace makes it active", () => {
    expect(scopeAt("/projects/A/maps/m1")).toEqual({ kind: "project", projectId: "A" })
  })

  it("names the global pages", () => {
    expect(scopeAt("/projects")).toEqual({ kind: "global", title: "All projects" })
    expect(scopeAt("/admin/users")).toEqual({ kind: "global", title: "Admin" })
    expect(scopeAt("/settings")).toEqual({ kind: "global", title: "Settings" })
    expect(scopeAt("/settings/about")).toEqual({ kind: "global", title: "Settings" })
    expect(scopeAt("/")).toEqual({ kind: "global", title: "Start" })
    expect(scopeAt("/foo")).toEqual({ kind: "global", title: "Not found" })
  })

  it("is the global Start page on the new-project route", () => {
    useLayoutStore.setState({ activeProjectId: "A" })
    expect(scopeAt("/projects/new")).toEqual({ kind: "global", title: "Start" })
  })

  it("keeps the raw id on a malformed escape instead of throwing", () => {
    expect(scopeAt("/projects/a%20b")).toEqual({ kind: "project", projectId: "a b" })
    expect(scopeAt("/projects/%E0%A4%A")).toEqual({ kind: "project", projectId: "%E0%A4%A" })
  })

  it("lets the page win over a stale active project", () => {
    useLayoutStore.setState({ activeProjectId: "A" })
    expect(scopeAt("/admin/users")).toEqual({ kind: "global", title: "Admin" })
  })
})
