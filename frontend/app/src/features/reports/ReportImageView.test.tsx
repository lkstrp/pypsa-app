import { render, screen } from "@testing-library/react"
import type { ReactNodeViewProps } from "@tiptap/react"
import { describe, expect, it, vi } from "vitest"
import { ReportImageView } from "./ReportImageView"

vi.mock("@tiptap/react", () => ({
  NodeViewWrapper: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
}))

const PID = "11111111-1111-1111-1111-111111111111"

const view = (src: string) =>
  render(
    <ReportImageView
      {...({
        node: { attrs: { src, alt: "fig" } },
        extension: { options: { projectId: PID } },
      } as unknown as ReactNodeViewProps)}
    />,
  )

describe("ReportImageView", () => {
  it("loads a workdir image from the app's inline file address", () => {
    view("figures/x.png")
    expect(screen.getByAltText("fig")).toHaveAttribute(
      "src",
      `/api/v1/projects/${PID}/files/figures/x.png?as=inline`,
    )
  })

  it("leaves an external src as written", () => {
    view("https://e.com/x.png")
    expect(screen.getByAltText("fig")).toHaveAttribute("src", "https://e.com/x.png")
  })
})
