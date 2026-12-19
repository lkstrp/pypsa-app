"""A compute backend's console tail over a bytes buffer, recording its calls."""

from __future__ import annotations

from runner import TailResponse


class FakeTail:
    """Serve `data` by offset as `console.ConsoleTail` does, or raise `raises`."""

    def __init__(
        self,
        data: str | bytes = b"",
        *,
        exited: bool = True,
        raises: Exception | None = None,
    ) -> None:
        self.data = data.encode() if isinstance(data, str) else data
        self.exited = exited
        self.raises = raises
        self.calls: list[tuple[int, int]] = []

    async def __call__(self, offset: int, limit: int) -> TailResponse:
        self.calls.append((offset, limit))
        if self.raises is not None:
            raise self.raises
        piece = self.data[offset : offset + limit]
        return TailResponse(
            stream="console",
            offset=offset,
            next_offset=offset + len(piece),
            data=piece.decode(),
            exited=self.exited,
        )
