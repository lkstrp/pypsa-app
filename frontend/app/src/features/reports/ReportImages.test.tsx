import { act, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { describe, expect, it } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { newReportEditor } from "./doc/editor"
import { ReportImagesProvider } from "./ReportImages"

const LINKS = "/api/v1/projects/p1/files/links"
const link = (url: string) => ({
  url,
  expires_at: "2030-01-01T00:00:00Z",
  source: "current",
  digest: null,
  size: 1,
})

/** Answers each mint request with the next list of urls, in order. */
function routeMints(http: FetchStub, ...answers: string[][]) {
  let call = 0
  http.route(LINKS, () => ({ items: answers[Math.min(call++, answers.length - 1)].map(link) }))
}
const mints = (http: FetchStub) => http.requests.filter((r) => r.path === LINKS)

function mount(md: string, http: FetchStub) {
  const editor = newReportEditor({
    content: md,
    editable: false,
    projectId: "p1",
  })
  const view = renderApp(
    <ReportImagesProvider editor={editor} projectId="p1">
      <EditorContent editor={editor} />
    </ReportImagesProvider>,
    { stub: http },
  )
  return { editor, ...view }
}

describe("report images", () => {
  it("mints N images in one batch and loads each from its link", async () => {
    const http = stubFetch()
    routeMints(http, ["https://f/a", "https://f/b", "https://f/c"])
    const { container, editor } = mount(
      "![a](figures/a.png)\n\n![b](figures/b.svg)\n\n![c](https://example.com/c.png)\n\n![a again](figures/a.png)",
      http,
    )
    await waitFor(() => expect(container.querySelector("img")?.getAttribute("src")).toBeTruthy())
    const srcs = [...container.querySelectorAll("img")].map((i) => i.getAttribute("src"))
    expect(srcs).toEqual(["https://f/a", "https://f/b", "https://example.com/c.png", "https://f/a"])
    expect(mints(http)).toHaveLength(1)
    const body = mints(http)[0].body as { items: { path: string }[] }
    expect(body.items.map((i) => i.path)).toEqual(["figures/a.png", "figures/b.svg"])
    editor.destroy()
  })

  it("re-mints once on a failed load, then leaves the image broken", async () => {
    const http = stubFetch()
    routeMints(http, ["https://f/1"], ["https://f/2"])
    const { container, editor } = mount("![a](a.png)", http)
    await waitFor(() =>
      expect(container.querySelector("img")?.getAttribute("src")).toBe("https://f/1"),
    )
    await act(async () => container.querySelector("img")!.dispatchEvent(new Event("error")))
    await waitFor(() =>
      expect(container.querySelector("img")?.getAttribute("src")).toBe("https://f/2"),
    )
    await act(async () => container.querySelector("img")!.dispatchEvent(new Event("error")))
    expect(mints(http)).toHaveLength(2)
    expect(container.querySelector("img")?.getAttribute("src")).toBe("https://f/2")
    editor.destroy()
  })
})
