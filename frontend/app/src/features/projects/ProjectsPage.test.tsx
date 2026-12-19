import { screen, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ME, VERSION, renderApp, stubFetch } from "@/test/query-harness"
import ProjectsPage from "./ProjectsPage"

describe("ProjectsPage", () => {
  it("shows the Projects title as the card's h1", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/", {
      data: [
        {
          id: "22222222-2222-2222-2222-222222222222",
          name: "Nordics 2040",
          description: null,
          effective_role: "owner",
          instance_visible: false,
          via_admin: false,
          created_at: "2026-01-01T00:00:00Z",
          updated_at: "2026-01-01T00:00:00Z",
          path: null,
          path_missing: false,
          name_is_default: false,
        },
      ],
      meta: { total: 1, offset: 0, limit: 25, count: 1 },
    })
    renderApp(<ProjectsPage />, {
      stub: http,
      route: "/projects",
      auth: { me: ME, version: VERSION },
    })
    await screen.findByText("Nordics 2040")
    const card = document.querySelector('[data-slot="shell-card"]') as HTMLElement
    expect(card).not.toBeNull()
    expect(within(card).getByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument()
  })
})
