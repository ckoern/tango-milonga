import pytest

from milonga.core.backend.fake import FakeBackend
from milonga.core.enums import DeviceAvailability, TangoState
from milonga.core.errors import RequestTimeout
from milonga.core.names import DeviceName, ServerName
from milonga.core.services.inventory import STATE_MAX_AGE, Inventory

DEVICE = DeviceName.parse("sys/tg_test/1")
MOTOR = DeviceName.parse("id09/motor/phi")
SERVER = ServerName.parse("IcePAP/id09")


async def test_snapshot_of_a_running_device(backend: FakeBackend) -> None:
    snapshot = await Inventory(backend).device_snapshot(DEVICE)
    assert snapshot.info.exported
    assert snapshot.state.state is TangoState.ON
    assert snapshot.info.class_name == "TangoTest"
    assert snapshot.error is None


async def test_snapshot_of_a_stopped_device_has_no_state(backend: FakeBackend) -> None:
    backend.stop_server("TangoTest/test")
    snapshot = await Inventory(backend).device_snapshot(DEVICE)
    assert snapshot.info.exported is False
    assert snapshot.state.state is TangoState.UNKNOWN


async def test_snapshot_of_a_missing_device_carries_the_error(backend: FakeBackend) -> None:
    snapshot = await Inventory(backend).device_snapshot(DeviceName.parse("no/such/device"))
    assert snapshot.error is not None
    assert "unknown device" in snapshot.error.message


async def test_server_snapshot_counts_devices_and_classes(backend: FakeBackend) -> None:
    snapshot = await Inventory(backend).server_snapshot(SERVER)
    assert snapshot.device_count == 3
    assert set(snapshot.classes) == {"IcePAPController", "IcePAPMotor"}
    assert snapshot.info.level == 2


async def test_tree_listing_is_lazy_per_level(backend: FakeBackend) -> None:
    inventory = Inventory(backend)
    assert "id09" in await inventory.domains()
    assert "motor" in await inventory.families("id09")
    assert set(await inventory.members("id09", "motor")) == {"phi", "theta"}


async def test_many_snapshots_load_concurrently(backend: FakeBackend) -> None:
    devices = await backend.get_device_list()
    snapshots = await Inventory(backend).device_snapshots(devices)
    assert len(snapshots) == len(devices)


async def test_resolve_accepts_names_and_aliases(backend: FakeBackend) -> None:
    inventory = Inventory(backend)
    assert await inventory.resolve("id09/motor/phi") == MOTOR
    assert await inventory.resolve("phi") == MOTOR
    assert await inventory.resolve("nothing") is None


async def test_recent_states_are_reused_until_they_age(backend: FakeBackend) -> None:
    now = [100.0]
    inventory = Inventory(backend, clock=lambda: now[0])
    device = DeviceName.parse("sys/tg_test/1")

    await inventory.recent_device_snapshots([device])
    await inventory.recent_device_snapshots([device])
    assert backend.call_log.count("get_device_state") == 1

    now[0] += STATE_MAX_AGE
    await inventory.recent_device_snapshots([device])
    assert backend.call_log.count("get_device_state") == 2

    await inventory.recent_device_snapshots([device], max_age=0)
    assert backend.call_log.count("get_device_state") == 3


async def test_unexported_devices_are_not_asked_for_their_state(backend: FakeBackend) -> None:
    inventory = Inventory(backend)
    (snapshot,) = await inventory.recent_device_snapshots([DeviceName.parse("id09/vac/gauge-1")])
    assert not snapshot.info.exported
    assert "get_device_state" not in backend.call_log


# ------------------------------------------------------- running or not, truly


async def test_a_device_that_answers_is_running(backend: FakeBackend) -> None:
    snapshot = await Inventory(backend).device_snapshot(DEVICE)
    assert snapshot.availability is DeviceAvailability.RUNNING
    assert snapshot.running


async def test_a_cleanly_stopped_device_is_not_exported(backend: FakeBackend) -> None:
    backend.stop_server("TangoTest/test")
    snapshot = await Inventory(backend).device_snapshot(DEVICE)
    assert snapshot.availability is DeviceAvailability.NOT_EXPORTED
    assert "get_device_state" not in backend.call_log


async def test_a_killed_server_leaves_a_stale_export(backend: FakeBackend) -> None:
    pid = backend.devices[DEVICE].pid
    backend.stop_server("TangoTest/test", hard=True)
    snapshot = await Inventory(backend).device_snapshot(DEVICE)
    assert snapshot.info.exported, "the database still says so"
    assert snapshot.info.pid == pid
    assert snapshot.availability is DeviceAvailability.NOT_RUNNING
    assert not snapshot.running


async def test_a_device_that_times_out_gives_no_answer(
    backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hung(device: DeviceName) -> None:
        raise RequestTimeout(f"{device} timed out")

    monkeypatch.setattr(backend, "get_device_state", hung)
    snapshot = await Inventory(backend).device_snapshot(DEVICE)
    assert snapshot.availability is DeviceAvailability.NO_ANSWER
    assert snapshot.error is not None


async def test_unknown_is_a_state_a_running_device_reports(backend: FakeBackend) -> None:
    backend.devices[DEVICE].state = TangoState.UNKNOWN
    snapshot = await Inventory(backend).device_snapshot(DEVICE)
    assert snapshot.running
    assert snapshot.state.state is TangoState.UNKNOWN
