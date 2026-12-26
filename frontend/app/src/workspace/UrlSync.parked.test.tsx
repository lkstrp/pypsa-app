/** UrlSync entering a project again at the address it was left at. */
import { act } from "@testing-library/react"
import { useEffect } from "react"
import { Route, Routes, useNavigate, type NavigateFunction } from "react-router"
import { expect, it } from "vitest"
import { renderApp, stubFetch } from "@/test/query-harness"
import { refOf, useLayoutStore } from "./layout/store"
import { resetLayoutStore } from "./layout/test-support"
import { UrlSync } from "./UrlSync"

const net = (path: string) => ({ kind: "network" as const, path, projectId: "p1" })
const s = () => useLayoutStore.getState()

it("restores a fold on Back without an undo step", async () => {
  resetLayoutStore()
  const router = {} as { navigate: NavigateFunction }
  function Host() {
    const navigate = useNavigate()
    useEffect(() => {
      router.navigate = navigate
    }, [navigate])
    return <UrlSync />
  }
  renderApp(
    <Routes>
      <Route path="/projects/:projectId/*" element={<Host />} />
    </Routes>,
    { route: "/projects/p1", stub: stubFetch() },
  )
  await act(async () => s().open(net("a")))
  await act(async () => s().newGroup(refOf(net("b")), "right", null, net("b")))
  const { present, past } = s().projects.p1.history

  await act(async () => s().setMaxGroups(1))
  await act(async () => router.navigate("/projects/p2"))
  await act(async () => s().setMaxGroups(3))
  await act(async () => router.navigate(-1))

  expect(s().activeProjectId).toBe("p1")
  expect(s().projects.p1.history.present).toEqual(present)
  expect(s().projects.p1.history.past).toEqual(past)
})
