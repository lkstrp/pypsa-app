/**
 * UrlSync while its own write is still in flight: the router commits a
 * navigation in a transition, so a layout change that renders before the
 * commit sees the old location and must not write the same address again.
 */
import { act, waitFor } from "@testing-library/react"
import { Suspense, use, useEffect, useState } from "react"
import { Route, Routes, useLocation } from "react-router"
import { expect, it } from "vitest"
import { activeSlice, useLayoutStore } from "./layout/store"
import { renderApp, stubFetch } from "@/test/query-harness"
import { UrlSync } from "./UrlSync"

it("does not repeat a write while the router has not committed it yet", async () => {
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  let release!: () => void
  const pending = new Promise<void>((r) => (release = r))
  // Suspends once the layout hash is the target, holding the router's transition open.
  function Hold() {
    if (useLocation().hash) use(pending)
    return null
  }
  const host = { settle: () => {} }
  function Host() {
    const [settled, setSettled] = useState(0)
    useEffect(() => {
      host.settle = () => setSettled((n) => n + 1)
    }, [])
    return (
      <>
        <UrlSync settled={settled} />
        <Hold />
      </>
    )
  }
  const keys: string[] = []
  function Probe() {
    const { key } = useLocation()
    if (keys.at(-1) !== key) keys.push(key)
    return null
  }
  renderApp(
    <Suspense fallback={null}>
      <Probe />
      <Routes>
        <Route path="/projects/:projectId/*" element={<Host />} />
      </Routes>
    </Suspense>,
    { route: "/projects/A/networks/n1", stub: stubFetch() },
  )

  await act(async () => host.settle())
  // Same encoding, new object, rendered while the write above is pending.
  await act(async () => {
    useLayoutStore.setState((s) => {
      const slice = activeSlice(s)!
      const present = structuredClone(slice.history.present)
      return {
        projects: { ...s.projects, A: { ...slice, history: { ...slice.history, present } } },
      }
    })
  })
  await act(async () => release())
  await waitFor(() => expect(keys.length).toBeGreaterThan(1))
  await act(async () => {})

  // The entry, then the one write: a repeated replace would mint a third key.
  expect(keys).toHaveLength(2)
})
