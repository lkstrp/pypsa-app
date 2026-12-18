import pytest

from runner import checkpoint
from tests.support.checkpoints import checkpoints


def test_callback_fires_once_across_two_hits() -> None:
    calls: list[str] = []
    with checkpoints() as arm:
        arm("a.b", lambda: calls.append("x"))
        checkpoint("a.b")
        checkpoint("a.b")
    assert calls == ["x"]


def test_unhit_checkpoint_fails_the_body() -> None:
    with pytest.raises(AssertionError, match=r"checkpoints never hit: \['a.b'\]"):
        with checkpoints() as arm:
            arm("a.b", lambda: None)


def test_raising_callback_propagates() -> None:
    def boom() -> None:
        raise RuntimeError("injected")

    with checkpoints() as arm:
        arm("a.b", boom)
        with pytest.raises(RuntimeError, match="injected"):
            checkpoint("a.b")
