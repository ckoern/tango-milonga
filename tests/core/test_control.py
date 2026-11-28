import pytest

from milonga.core.backend.fake import FakeBackend
from milonga.core.enums import HostState, ServerRunState
from milonga.core.names import ServerName
from milonga.core.services.control import StarterControl, build_host_snapshot
from milonga.core.services.starter_protocol import ServerLine

HOST = "id09-srv-02"
VACUUM = ServerName.parse("Vacuum/id09-front")
TEST = ServerName.parse("TangoTest/test")


async def test_snapshot_reports_mixed_state_and_levels(control: StarterControl) -> None:
    snapshot = await control.host_snapshot(HOST, group="Beamline")
    assert snapshot.state is HostState.MIXED
    assert snapshot.group == "Beamline"
    assert snapshot.levels == (1, 2, 3)
    assert snapshot.stopped_count == 1


async def test_snapshot_is_ordered_by_startup_level(control: StarterControl) -> None:
    snapshot = await control.host_snapshot(HOST)
    levels = [server.info.level for server in snapshot.servers]
    assert levels == sorted(levels)


async def test_starting_a_server_makes_the_host_nominal(control: StarterControl) -> None:
    await control.start_server(HOST, VACUUM)
    assert (await control.host_snapshot(HOST)).state is HostState.ALL_RUNNING


async def test_stopping_and_restarting_a_server(
    control: StarterControl, backend: FakeBackend
) -> None:
    await control.stop_server(HOST, TEST)
    assert backend.servers[TEST].run_state is ServerRunState.STOPPED
    await control.restart_server(HOST, TEST)
    assert backend.servers[TEST].run_state is ServerRunState.RUNNING


async def test_level_commands_act_on_one_level_only(control: StarterControl) -> None:
    await control.stop_level(HOST, 2)
    snapshot = await control.host_snapshot(HOST)
    by_level = {server.name: server for server in snapshot.servers}
    assert by_level[ServerName.parse("IcePAP/id09")].run_state is ServerRunState.STOPPED
    assert by_level[TEST].run_state is ServerRunState.RUNNING


async def test_hard_kill_and_log(control: StarterControl) -> None:
    await control.hard_kill_server(HOST, TEST)
    assert "killed" in await control.read_log(HOST, TEST)


async def test_running_and_stopped_server_lists(control: StarterControl) -> None:
    running = await control.running_servers(HOST)
    stopped = await control.stopped_servers(HOST)
    assert TEST in running
    assert VACUUM in stopped


async def test_unreachable_host_yields_an_error_snapshot(control: StarterControl) -> None:
    snapshot = await control.host_snapshot("id09-vac-01")
    assert snapshot.state is HostState.UNREACHABLE
    assert snapshot.error is not None
    assert snapshot.servers == ()


async def test_snapshots_load_every_host(control: StarterControl, backend: FakeBackend) -> None:
    hosts = await backend.get_host_list()
    snapshots = await control.host_snapshots(hosts, groups={"id09-srv-02": "Beamline"})
    assert len(snapshots) == len(hosts)
    assert {snapshot.name for snapshot in snapshots} == set(hosts)
    assert any(snapshot.state is HostState.UNREACHABLE for snapshot in snapshots)


async def test_set_server_control_writes_the_database(
    control: StarterControl, backend: FakeBackend
) -> None:
    await control.set_server_control(VACUUM, HOST, level=4)
    assert (await backend.get_server_info(VACUUM)).level == 4
    snapshot = await control.host_snapshot(HOST)
    assert {server.name: server.info.level for server in snapshot.servers}[VACUUM] == 4


async def test_a_new_host_in_the_record_does_not_move_the_server(
    control: StarterControl, backend: FakeBackend
) -> None:
    await control.set_server_control(TEST, "id09-srv-01", level=2)
    assert (await backend.get_server_info(TEST)).host == "id09-srv-01"
    still_here = {server.name for server in (await control.host_snapshot(HOST)).servers}
    assert TEST in still_here
    elsewhere = {server.name for server in (await control.host_snapshot("id09-srv-01")).servers}
    assert TEST not in elsewhere


async def test_starting_a_server_runs_it_on_the_starters_host(
    control: StarterControl, backend: FakeBackend
) -> None:
    await control.stop_server(HOST, TEST)
    await control.start_server("id09-srv-01", TEST)
    assert TEST in {server.name for server in (await control.host_snapshot("id09-srv-01")).servers}


async def test_a_missing_log_reads_as_empty(control: StarterControl) -> None:
    assert await control.read_log(HOST, TEST) == ""


def test_uncontrolled_servers_do_not_decide_the_host_state() -> None:
    lines = [
        ServerLine(ServerName("A", "1"), ServerRunState.RUNNING, True, 1),
        ServerLine(ServerName("B", "1"), ServerRunState.STOPPED, False, 0),
    ]
    assert build_host_snapshot("h", lines).state is HostState.ALL_RUNNING


def test_unreported_servers_are_kept_as_uncontrolled() -> None:
    from milonga.core.model import ServerInfo, ServerSnapshot

    extra = ServerSnapshot(ServerInfo(ServerName("B", "1"), "h"), ServerRunState.RUNNING)
    snapshot = build_host_snapshot(
        "h",
        [ServerLine(ServerName("A", "1"), ServerRunState.RUNNING, True, 1)],
        uncontrolled=[extra],
    )
    assert len(snapshot.servers) == 2
    assert snapshot.servers[0] is extra
    assert snapshot.state is HostState.ALL_RUNNING


async def test_an_uncontrolled_server_is_probed_through_its_admin_device(
    control: StarterControl, backend: FakeBackend
) -> None:
    server = backend.register_server("Spare/one", HOST, running=True)
    snapshot = await control.host_snapshot(HOST)
    probed = next(item for item in snapshot.servers if item.name == server.name)
    assert probed.run_state is ServerRunState.RUNNING
    assert not probed.info.is_controlled
    backend.stop_server(server.name)
    stopped = await control.probe_server(HOST, server.name)
    assert stopped.run_state is ServerRunState.STOPPED


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([ServerRunState.RUNNING, ServerRunState.RUNNING], HostState.ALL_RUNNING),
        ([ServerRunState.STOPPED, ServerRunState.STOPPED], HostState.ALL_STOPPED),
        ([ServerRunState.RUNNING, ServerRunState.STOPPED], HostState.MIXED),
        ([ServerRunState.RUNNING, ServerRunState.CHANGING], HostState.CHANGING),
    ],
)
def test_host_state_aggregation(states: list[ServerRunState], expected: HostState) -> None:
    lines = [
        ServerLine(ServerName("S", str(index)), state, True, 1)
        for index, state in enumerate(states)
    ]
    assert build_host_snapshot("h", lines).state is expected


async def test_start_all_walks_the_levels_in_order(
    control: StarterControl, backend: FakeBackend
) -> None:
    await control.stop_all(await control.host_snapshot(HOST))
    stopped = await control.host_snapshot(HOST)
    assert stopped.state is HostState.ALL_STOPPED
    await control.start_all(stopped)
    assert (await control.host_snapshot(HOST)).state is HostState.ALL_RUNNING


def test_a_starter_with_nothing_to_control_is_idle() -> None:
    uncontrolled = [ServerLine(ServerName("A", "1"), ServerRunState.STOPPED, False, 0)]
    assert build_host_snapshot("h", uncontrolled).state is HostState.IDLE
    assert build_host_snapshot("h", []).state is HostState.IDLE


async def test_an_uncontrolled_server_is_stopped_through_its_admin_device(
    control: StarterControl, backend: FakeBackend
) -> None:
    spare = backend.register_server("Spare/two", HOST, running=True)
    await control.stop_server(HOST, spare.name)
    assert backend.servers[spare.name].run_state is ServerRunState.STOPPED


async def test_restart_confirms_the_server_came_back(backend: FakeBackend) -> None:
    control = StarterControl(backend, exit_grace=0.0)
    before = backend.servers[TEST].pid
    await control.restart_server(HOST, TEST)
    assert backend.servers[TEST].run_state is ServerRunState.RUNNING
    assert backend.servers[TEST].pid != before


async def test_a_start_that_never_lands_is_reported_not_repeated(
    backend: FakeBackend,
) -> None:
    from milonga.core.errors import CommandFailed

    control = StarterControl(backend, start_timeout=0.05)
    backend.stop_server(TEST)
    starts: list[str] = []
    original = backend.start_server
    backend.start_server = lambda name, **kwargs: starts.append(str(name))  # type: ignore[method-assign]
    try:
        with pytest.raises(CommandFailed, match="did not register within"):
            await control.start_and_confirm(HOST, TEST)
    finally:
        backend.start_server = original  # type: ignore[method-assign]
    assert starts == [str(TEST)]


async def test_a_server_the_starter_does_not_list_waits_out_the_grace(
    backend: FakeBackend,
) -> None:
    import time

    elsewhere = backend.register_server("Spare/three", "id09-srv-01", running=True)
    control = StarterControl(backend, exit_grace=0.2)
    await control.stop_server(HOST, elsewhere.name)
    began = time.monotonic()
    await control.start_server(HOST, elsewhere.name)
    assert time.monotonic() - began >= 0.2


async def test_a_listed_uncontrolled_server_waits_on_the_starter(backend: FakeBackend) -> None:
    import time

    spare = backend.register_server("Spare/four", HOST, running=True)
    control = StarterControl(backend, exit_grace=5.0)
    await control.stop_server(HOST, spare.name)
    began = time.monotonic()
    await control.start_server(HOST, spare.name)
    assert time.monotonic() - began < 1.0


async def test_a_controlled_server_waits_on_the_starter_not_the_grace(
    backend: FakeBackend,
) -> None:
    import time

    control = StarterControl(backend, exit_grace=5.0)
    await control.stop_server(HOST, TEST)
    began = time.monotonic()
    await control.start_server(HOST, TEST)
    assert time.monotonic() - began < 1.0
    assert backend.servers[TEST].run_state is ServerRunState.RUNNING


async def test_a_server_stopped_elsewhere_starts_at_once(backend: FakeBackend) -> None:
    import time

    control = StarterControl(backend, exit_grace=5.0)
    backend.stop_server(TEST)
    began = time.monotonic()
    await control.start_server(HOST, TEST)
    assert time.monotonic() - began < 1.0


async def test_a_server_name_with_an_at_sign_is_listed(
    control: StarterControl, backend: FakeBackend
) -> None:
    server = backend.register_server("Spare/id09-srv-02@70", HOST, running=True)
    snapshot = await control.host_snapshot(HOST)
    assert snapshot.error is None
    assert any(item.name == server.name for item in snapshot.servers)


async def test_one_failing_host_does_not_break_the_others(
    control: StarterControl, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = await backend.get_host_list()
    original = backend.get_host_server_list

    async def broken(host: str) -> tuple[ServerName, ...]:
        if host == HOST:
            raise ValueError("unexpected data")
        return await original(host)

    monkeypatch.setattr(backend, "get_host_server_list", broken)
    snapshots = {snapshot.name: snapshot for snapshot in await control.host_snapshots(hosts)}
    assert set(snapshots) == set(hosts)
    failed = snapshots[HOST]
    assert failed.state is HostState.UNREACHABLE
    assert failed.error is not None
    assert failed.error.reason == "ValueError"
    assert any(s.error is None for name, s in snapshots.items() if name != HOST)


# --------------------------------------------- running means answering, not exported


async def test_a_killed_server_is_not_running(
    control: StarterControl, backend: FakeBackend
) -> None:
    backend.stop_server(TEST, hard=True)
    assert (await backend.get_device_info(TEST.admin_device)).exported, "a stale export"
    assert not await control.is_running(TEST)
    state, _device = await control.admin_run_state(TEST)
    assert state is ServerRunState.STOPPED


async def test_a_hung_server_still_runs(
    control: StarterControl, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    from milonga.core.errors import RequestTimeout
    from milonga.core.names import DeviceName

    async def hung(device: DeviceName) -> float:
        raise RequestTimeout(f"{device} timed out")

    monkeypatch.setattr(backend, "ping", hung)
    assert await control.is_running(TEST), "starting it again would make a second process"
    state, _device = await control.admin_run_state(TEST)
    assert state is ServerRunState.NOT_RESPONDING


async def test_a_start_after_a_crash_waits_for_the_new_process(backend: FakeBackend) -> None:
    from milonga.core.errors import CommandFailed

    control = StarterControl(backend, start_timeout=0.05, exit_grace=0.0)
    backend.stop_server(TEST, hard=True)
    original = backend.start_server
    backend.start_server = lambda name, **kwargs: None  # type: ignore[method-assign]
    try:
        with pytest.raises(CommandFailed, match="did not register within"):
            await control.start_and_confirm(HOST, TEST)
    finally:
        backend.start_server = original  # type: ignore[method-assign]


async def test_a_crashed_server_can_be_restarted(backend: FakeBackend) -> None:
    control = StarterControl(backend, stop_timeout=0.5, exit_grace=0.0)
    backend.stop_server(TEST, hard=True)
    await control.restart_server(HOST, TEST)
    assert backend.servers[TEST].run_state is ServerRunState.RUNNING
    assert await control.is_running(TEST)


async def test_an_uncontrolled_server_that_crashed_is_probed_as_stopped(
    control: StarterControl, backend: FakeBackend
) -> None:
    server = backend.register_server("Spare/one", HOST, running=True)
    backend.stop_server(server.name, hard=True)
    probed = await control.probe_server(HOST, server.name)
    assert probed.run_state is ServerRunState.STOPPED
    assert probed.pid is None, "not the PID of a process that is gone"
