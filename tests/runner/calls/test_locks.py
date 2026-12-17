import asyncio
from pathlib import Path

from runner.calls._locks import WorkdirLeases, WorkdirLocks


async def test_the_same_path_gives_the_same_lock(tmp_path: Path) -> None:
    locks = WorkdirLocks()
    assert locks.lock(tmp_path) is locks.lock(tmp_path)


async def test_different_paths_give_different_locks(tmp_path: Path) -> None:
    locks = WorkdirLocks()
    assert locks.lock(tmp_path / "a") is not locks.lock(tmp_path / "b")


async def test_two_tables_share_no_lock(tmp_path: Path) -> None:
    assert WorkdirLocks().lock(tmp_path) is not WorkdirLocks().lock(tmp_path)


async def test_a_held_lock_serialises_a_second_caller(tmp_path: Path) -> None:
    locks = WorkdirLocks()
    order: list[str] = []
    entered = asyncio.Event()
    release = asyncio.Event()

    async def first() -> None:
        async with locks.lock(tmp_path):
            order.append("first in")
            entered.set()
            await release.wait()
            order.append("first out")

    async def second() -> None:
        await entered.wait()
        async with locks.lock(tmp_path):
            order.append("second in")

    tasks = [asyncio.create_task(first()), asyncio.create_task(second())]
    await entered.wait()
    await asyncio.sleep(0)
    assert order == ["first in"]
    release.set()
    await asyncio.gather(*tasks)
    assert order == ["first in", "first out", "second in"]


async def test_a_call_in_a_parent_blocks_removal_below_it() -> None:
    leases = WorkdirLeases()
    async with leases.call(Path("/projects/team")):
        assert not leases.try_remove(Path("/projects/team/inner"))


async def test_a_removal_below_blocks_a_call_in_the_parent() -> None:
    leases = WorkdirLeases()
    assert leases.try_remove(Path("/projects/team/inner"))
    entering = asyncio.create_task(_enter(leases, Path("/projects/team")))
    await asyncio.sleep(0)  # the call tries once and goes back to polling
    assert not entering.done()
    leases.done_removing(Path("/projects/team/inner"))
    await asyncio.wait_for(entering, 1)


async def test_disjoint_workdirs_stay_independent() -> None:
    leases = WorkdirLeases()
    async with leases.call(Path("/projects/team")):
        assert leases.try_remove(Path("/projects/other"))


async def _enter(leases: WorkdirLeases, cwd: Path) -> None:
    async with leases.call(cwd):
        pass
