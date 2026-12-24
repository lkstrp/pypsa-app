/** A failed map read shows an error with Retry instead of the empty state. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, expect, it } from "vitest"
import { PROJECT, renderApp, stubFetch, testQueryClient } from "@/test/query-harness"
import { useMapDocStore } from "./doc"
import { useMapUiStore } from "./ui"
import LayersView from "./LayersView"
import { InMapTab, seedMapTab } from "@/test/fixtures/map/tab-fixture"

beforeEach(() => {
  useMapDocStore.setState(useMapDocStore.getInitialState())
  useMapUiStore.setState(useMapUiStore.getInitialState())
})

it("offers Retry when the read failed and there is no draft", async () => {
  const http = stubFetch()
  http.route("/api/v1/projects/p1", {
    ...PROJECT,
    id: "p1",
    effective_role: "editor",
  })
  http.route("/api/v1/projects/p1/documents/m1", { detail: "boom" }, 500)
  seedMapTab()
  renderApp(
    <InMapTab>
      <LayersView desc={{ kind: "map", projectId: "p1", mapId: "m1" }} />
    </InMapTab>,
    { stub: http, client: testQueryClient() },
  )
  const retry = await screen.findByRole("button", { name: "Retry" })
  expect(screen.queryByText("No layers yet")).toBeNull()
  const before = http.requests.filter((r) => r.path === "/api/v1/projects/p1/documents/m1").length
  await userEvent.click(retry)
  await screen.findByRole("button", { name: "Retry" })
  expect(
    http.requests.filter((r) => r.path === "/api/v1/projects/p1/documents/m1").length,
  ).toBeGreaterThan(before)
})
