import { fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { Axis, TimeSelection } from "./axis"
import { TimeStrip } from "./TimeStrip"

const HOUR = 60 * 60 * 1000
const DAY = 24 * HOUR
const START = Date.parse("2024-01-01T00:00:00.000Z")

/** A 10-day hourly horizon, 240 snapshots - `D` yields exactly 10 buckets. */
const axis: Axis = {
  datetime: true,
  snapshots: Array.from({ length: 240 }, (_, i) => START + i * HOUR),
  start: START,
  end: START + 10 * DAY,
  buckets: {
    M: [START],
    W: [START, START + 7 * DAY],
    D: Array.from({ length: 10 }, (_, i) => START + i * DAY),
  },
  offered: ["all", "M", "W", "D", "snapshot"],
}

/** 400 hourly snapshots - dense enough that the raw `snapshot` axis bands at the 600px fallback width. */
const denseAxis: Axis = {
  datetime: true,
  snapshots: Array.from({ length: 400 }, (_, i) => START + i * HOUR),
  start: START,
  end: START + 400 * HOUR,
  buckets: {
    M: [START],
    W: [START, START + 7 * DAY, START + 14 * DAY],
    D: Array.from({ length: 17 }, (_, i) => START + i * DAY),
  },
  offered: ["all", "M", "W", "D", "snapshot"],
}

describe("TimeStrip", () => {
  it("renders nothing when axis is null", () => {
    const { container } = render(
      <TimeStrip
        axis={null}
        value={{ step: "D", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    expect(container.firstChild).toBeNull()
  })

  it("measures the track width once the container mounts, not just at the initial (axis-null) render", () => {
    const original = Object.getOwnPropertyDescriptor(Element.prototype, "clientWidth")!
    Object.defineProperty(Element.prototype, "clientWidth", { configurable: true, get: () => 240 })
    try {
      const { container, rerender } = render(
        <TimeStrip
          axis={null}
          value={{ step: "D", index: 0 }}
          onChange={vi.fn()}
          onCommit={vi.fn()}
          playing={false}
          onPlayingChange={() => {}}
        />,
      )
      rerender(
        <TimeStrip
          axis={axis}
          value={{ step: "D", index: 0 }}
          onChange={vi.fn()}
          onCommit={vi.fn()}
          playing={false}
          onPlayingChange={() => {}}
        />,
      )
      expect(container.querySelector('[data-slot="time-track"]')?.getAttribute("width")).toBe("240")
    } finally {
      Object.defineProperty(Element.prototype, "clientWidth", original)
    }
  })

  it("resolution toggle to Day emits onChange and onCommit with step D index 0", async () => {
    const onChange = vi.fn()
    const onCommit = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "all", index: 0 }}
        onChange={onChange}
        onCommit={onCommit}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    await userEvent.click(screen.getByRole("button", { name: "Day" }))
    const expected: TimeSelection = { step: "D", index: 0 }
    expect(onChange).toHaveBeenCalledWith(expected)
    expect(onCommit).toHaveBeenCalledWith(expected)
  })

  it("a sparse 10-bucket axis renders one bucket tick per bucket at the 600px fallback width", () => {
    const { container } = render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    expect(container.querySelectorAll('[data-tick="bucket"]')).toHaveLength(10)
  })

  it("a dense 400-snapshot axis renders a snapshot density band instead of individual ticks", () => {
    const { container } = render(
      <TimeStrip
        axis={denseAxis}
        value={{ step: "snapshot", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    expect(container.querySelector('[data-band="snapshot"]')).not.toBeNull()
  })

  it("shows the bucket label and position for the selection", () => {
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 3 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    expect(screen.getByText("4 Jan 2024")).toBeInTheDocument()
    expect(screen.getByText("4 / 10")).toBeInTheDocument()
  })

  it("hides the position readout at all", () => {
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "all", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    expect(screen.queryByText(/^1 \/ /)).not.toBeInTheDocument()
  })

  it("arrow right on the slider emits onChange with index + 1 and onCommit on key release", async () => {
    const onChange = vi.fn()
    const onCommit = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 3 }}
        onChange={onChange}
        onCommit={onCommit}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    const input = screen.getByRole("slider")
    input.focus()
    await userEvent.keyboard("{ArrowRight}")

    expect(onChange).toHaveBeenCalledWith({ step: "D", index: 4 })
    expect(onCommit).toHaveBeenCalledWith({ step: "D", index: 4 })
  })

  it("a modified arrow on the slider is left alone so a shortcut can claim it", () => {
    const onChange = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 3 }}
        onChange={onChange}
        onCommit={() => {}}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    const input = screen.getByRole("slider")
    input.focus()
    for (const mod of ["metaKey", "ctrlKey", "altKey"]) {
      const notPrevented = fireEvent.keyDown(input, { key: "ArrowRight", [mod]: true })
      expect(notPrevented).toBe(true)
    }
    expect(onChange).not.toHaveBeenCalled()
  })

  it("releasing a non-arrow key on the slider does not commit", () => {
    const onChange = vi.fn()
    const onCommit = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 3 }}
        onChange={onChange}
        onCommit={onCommit}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    const input = screen.getByRole("slider")
    input.focus()
    // A Tab landing focus on the slider fires a keyup too - it must not
    // commit a selection nobody actually chose.
    fireEvent.keyUp(input, { key: "Tab" })

    expect(onCommit).not.toHaveBeenCalled()
  })

  it("play is disabled at all", () => {
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "all", index: 0 }}
        onChange={vi.fn()}
        onCommit={vi.fn()}
        playing={false}
        onPlayingChange={() => {}}
      />,
    )
    expect(screen.getByRole("button", { name: "Play" })).toBeDisabled()
  })

  it("play at the last bucket wraps to the first and asks the owner to start", async () => {
    const onChange = vi.fn()
    const onPlayingChange = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 9 }}
        onChange={onChange}
        onCommit={vi.fn()}
        playing={false}
        onPlayingChange={onPlayingChange}
      />,
    )

    await userEvent.click(screen.getByRole("button", { name: "Play" }))

    expect(onChange).toHaveBeenCalledWith({ step: "D", index: 0 })
    expect(onPlayingChange).toHaveBeenCalledWith(true)
  })

  it("pause asks the owner to stop and commits the shown bucket", async () => {
    const onCommit = vi.fn()
    const onPlayingChange = vi.fn()
    render(
      <TimeStrip
        axis={axis}
        value={{ step: "D", index: 4 }}
        onChange={vi.fn()}
        onCommit={onCommit}
        playing
        onPlayingChange={onPlayingChange}
      />,
    )

    await userEvent.click(screen.getByRole("button", { name: "Pause" }))

    expect(onPlayingChange).toHaveBeenCalledWith(false)
    expect(onCommit).toHaveBeenCalledWith({ step: "D", index: 4 })
  })
})
