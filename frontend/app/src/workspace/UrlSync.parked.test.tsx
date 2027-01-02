/** UrlSync entering a project again at the address it was left at. */
import { act, cleanup } from "@testing-library/react"
import { useEffect } from "react"
import { Route, Routes, useLocation, useNavigate, type NavigateFunction } from "react-router"
import { toast } from "sonner"
import { beforeEach, expect, it, vi } from "vitest"
import { bindUser } from "@/lib/user-storage"
import { ME, renderApp, stubFetch } from "@/test/query-harness"
import { refOf, useLayoutStore } from "./layout/store"
import { resetLayoutStore, stageKeys } from "./layout/test-support"
import { UrlSync } from "./UrlSync"

const net = (path: string) => ({ kind: "network" as const, path, projectId: "p1" })
const s = () => useLayoutStore.getState()

beforeEach(() => bindUser(ME.id))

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

it("reloads a stage over the tab limit without calling its own address unreadable", async () => {
  resetLayoutStore()
  const error = vi.spyOn(toast, "error")
  let address = ""
  function Host() {
    const { pathname, hash } = useLocation()
    useEffect(() => {
      address = pathname + hash
    }, [pathname, hash])
    return <UrlSync />
  }
  const load = (route: string) =>
    renderApp(
      <Routes>
        <Route path="/projects/:projectId/*" element={<Host />} />
      </Routes>,
      { route, stub: stubFetch() },
    )
  load("/projects/p1")
  for (let i = 0; i < 50; i++) await act(async () => s().open(net(`n${i}`)))
  expect(address).toMatch(/^\/projects\/p1#v2\//)
  await act(async () => s().open(net("n50")))
  expect(stageKeys()).toHaveLength(51)

  cleanup()
  await useLayoutStore.persist.rehydrate()
  load(address)

  expect(stageKeys()).toHaveLength(50)
  expect(error).not.toHaveBeenCalled()
  // The next change writes the cut layout's address again.
  await act(async () => s().close(refOf(net("n0"))))
  expect(address).toMatch(/^\/projects\/p1#v2\//)
})
