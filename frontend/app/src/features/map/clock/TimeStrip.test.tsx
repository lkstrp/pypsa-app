import { useState } from "react"
import { act, fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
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

/** A single-day horizon, whose only `D` bucket leaves nothing to choose. */
const oneDayAxis: Axis = {
  ...axis,
  snapshots: axis.snapshots.slice(0, 24),
  end: START + DAY,
  buckets: { M: [START], W: [START], D: [START] },
}

/** Owns the selection like the map does, so the slider's value follows each change. */
function Host({
  initial,
  onChange = () => {},
  onCommit = () => {},
}: {
  initial: TimeSelection
  onChange?: (sel: TimeSelection) => void
  onCommit?: (sel: TimeSelection) => void
}) {
  const [value, setValue] = useState(initial)
  const [playing, setPlaying] = useState(false)
  return (
    <TimeStrip
      axis={axis}
      value={value}
      onChange={(sel) => {
        onChange(sel)
        setValue(sel)
      }}
      onCommit={onCommit}
      playing={playing}
      onPlayingChange={setPlaying}
    />
  )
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

  it("the slider carries the strip's name and speaks its label", () => {
    render(<Host initial={{ step: "D", index: 3 }} />)
    const slider = screen.getByRole("slider", { name: "Time" })
    expect(slider).toHaveAttribute("aria-valuetext", "4 Jan 2024")
  })

  it("has no slider at all", () => {
    render(<Host initial={{ step: "all", index: 0 }} />)
    expect(screen.queryByRole("slider")).not.toBeInTheDocument()
  })

  it("a single step disables the slider without a warning", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {})
    const error = vi.spyOn(console, "error").mockImplementation(() => {})
    try {
      render(
        <TimeStrip
          axis={oneDayAxis}
          value={{ step: "D", index: 0 }}
          onChange={vi.fn()}
          onCommit={vi.fn()}
          playing={false}
          onPlayingChange={() => {}}
        />,
      )
      expect(screen.getByRole("slider")).toBeDisabled()
      expect(warn).not.toHaveBeenCalled()
      expect(error).not.toHaveBeenCalled()
    } finally {
      warn.mockRestore()
      error.mockRestore()
    }
  })

  it("a modified arrow reaches the window's shortcuts and changes nothing", () => {
    const onChange = vi.fn()
    const seen: boolean[] = []
    const shortcuts = (e: KeyboardEvent) => seen.push(e.defaultPrevented)
    window.addEventListener("keydown", shortcuts)
    try {
      render(<Host initial={{ step: "D", index: 3 }} onChange={onChange} />)
      for (const mod of ["metaKey", "ctrlKey", "altKey"]) {
        fireEvent.keyDown(screen.getByRole("slider"), { key: "ArrowRight", [mod]: true })
      }
    } finally {
      window.removeEventListener("keydown", shortcuts)
    }
    expect(seen).toEqual([false, false, false])
    expect(onChange).not.toHaveBeenCalled()
  })

  describe("saving a keyed step", () => {
    beforeEach(() => vi.useFakeTimers())
    afterEach(() => vi.useRealTimers())

    function setup(index = 3) {
      const onChange = vi.fn()
      const onCommit = vi.fn()
      const { unmount } = render(
        <Host initial={{ step: "D", index }} onChange={onChange} onCommit={onCommit} />,
      )
      const slider = screen.getByRole("slider")
      act(() => slider.focus())
      return { onChange, onCommit, slider, unmount }
    }
    const wait = () => act(() => vi.advanceTimersByTime(5000))

    it("an arrow moves one step and saves on release", () => {
      const { onChange, onCommit, slider } = setup()
      fireEvent.keyDown(slider, { key: "ArrowRight" })
      expect(onChange.mock.calls).toEqual([[{ step: "D", index: 4 }]])
      expect(onCommit).not.toHaveBeenCalled()

      fireEvent.keyUp(slider, { key: "ArrowRight" })
      wait()
      expect(onCommit.mock.calls).toEqual([[{ step: "D", index: 4 }]])
    })

    it("Shift+arrow moves one step like a plain arrow", () => {
      const { onChange, slider } = setup()
      fireEvent.keyDown(slider, { key: "ArrowRight", shiftKey: true })
      expect(onChange.mock.calls).toEqual([[{ step: "D", index: 4 }]])
    })

    it("PageUp and PageDown jump a tenth of the range, stop at the ends and save on release", () => {
      const onChange = vi.fn()
      const onCommit = vi.fn()
      render(
        <Host initial={{ step: "snapshot", index: 200 }} onChange={onChange} onCommit={onCommit} />,
      )
      const slider = screen.getByRole("slider")
      for (const key of ["PageDown", "PageUp", "PageUp", "PageUp"])
        fireEvent.keyDown(slider, { key })
      expect(onChange.mock.calls.map(([sel]) => sel.index)).toEqual([176, 200, 224, 239])
      expect(onCommit).not.toHaveBeenCalled()
      fireEvent.keyUp(slider, { key: "PageUp" })
      expect(onCommit.mock.calls).toEqual([[{ step: "snapshot", index: 239 }]])
    })

    it("a held arrow moves at every repeat and saves once", () => {
      const { onChange, onCommit, slider } = setup(9)
      for (let i = 0; i < 9; i++) {
        fireEvent.keyDown(slider, { key: "ArrowLeft", repeat: i > 0 })
        act(() => vi.advanceTimersByTime(30))
      }
      expect(onChange.mock.calls.map(([sel]) => sel.index)).toEqual([8, 7, 6, 5, 4, 3, 2, 1, 0])
      fireEvent.keyUp(slider, { key: "ArrowLeft" })
      wait()
      expect(onCommit.mock.calls).toEqual([[{ step: "D", index: 0 }]])
    })

    it("saves once after the last step when the release never arrives", () => {
      const { onCommit, slider } = setup()
      fireEvent.keyDown(slider, { key: "ArrowRight" })
      fireEvent.keyDown(slider, { key: "ArrowRight" })
      wait()
      expect(onCommit.mock.calls).toEqual([[{ step: "D", index: 5 }]])
    })

    it("leaving the slider saves a pending step once", () => {
      const { onCommit, slider } = setup()
      fireEvent.keyDown(slider, { key: "ArrowRight" })
      act(() => slider.blur())
      expect(onCommit.mock.calls).toEqual([[{ step: "D", index: 4 }]])
      wait()
      expect(onCommit).toHaveBeenCalledTimes(1)
    })

    it("focus, a Tab release and leaving save nothing by themselves", () => {
      const { onCommit, slider } = setup()
      fireEvent.keyUp(slider, { key: "Tab" })
      act(() => slider.blur())
      wait()
      expect(onCommit).not.toHaveBeenCalled()
    })

    it("Play drops the pending save", () => {
      const { onCommit, slider } = setup()
      fireEvent.keyDown(slider, { key: "ArrowRight" })
      fireEvent.click(screen.getByRole("button", { name: "Play" }))
      wait()
      expect(onCommit).not.toHaveBeenCalled()
    })

    it("changing the step saves only the new step", () => {
      const { onCommit, slider } = setup()
      fireEvent.keyDown(slider, { key: "ArrowRight" })
      fireEvent.click(screen.getByRole("button", { name: "Week" }))
      wait()
      expect(onCommit.mock.calls).toEqual([[{ step: "W", index: 0 }]])
    })

    it("unmounting drops the pending save", () => {
      const { onCommit, slider, unmount } = setup()
      fireEvent.keyDown(slider, { key: "ArrowRight" })
      unmount()
      wait()
      expect(onCommit).not.toHaveBeenCalled()
    })
  })
})
