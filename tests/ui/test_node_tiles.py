"""Tiles for the members of a branch."""

import pytest

from milonga.core.backend.fake import FakeBackend
from milonga.core.enums import StateCategory
from milonga.core.names import DeviceName
from milonga.ui.context import AppContext, Target, TargetKind
from milonga.ui.menus import entry, labels
from milonga.ui.navigator import Scope
from milonga.ui.panels import create_panel
from milonga.ui.panels.node_tiles import NodeTilesPanel
from milonga.ui.theme import Tokens


async def _tiles(context: AppContext, tokens: Tokens, scope: Scope, *path: str) -> NodeTilesPanel:
    panel = create_panel(context, tokens, Target.tiles(scope.name, path))
    assert isinstance(panel, NodeTilesPanel)
    await panel.idle()
    return panel


async def test_a_domain_shows_its_families(context: AppContext, tokens: Tokens) -> None:
    panel = await _tiles(context, tokens, Scope.DEVICES, "sys")
    assert set(panel.grid.cards) == {"access_control", "database", "tg_test"}
    tg_test = panel.grid.card("tg_test")
    assert tg_test is not None
    assert tg_test.chip.text() == "1/1", "one device, exported"
    assert tg_test.left.text() == "1 device"
    assert panel.title == "sys"
    assert "3 families" in panel.summary.text()


async def test_a_family_with_a_stopped_device_is_marked(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    backend.stop_server("TangoTest/test")
    panel = await _tiles(context, tokens, Scope.DEVICES, "sys")
    card = panel.grid.card("tg_test")
    assert card is not None
    assert card.chip.text() == "0/1"


async def test_a_server_executable_shows_its_instances(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    backend.register_server("TangoTest/spare", "id09-srv-02")
    panel = await _tiles(context, tokens, Scope.SERVERS, "TangoTest")
    assert set(panel.grid.cards) == {"test", "spare"}
    running = panel.grid.card("test")
    stopped = panel.grid.card("spare")
    assert running is not None and stopped is not None
    assert running.chip.text() == "1/1", "a server counts its devices, as any branch"
    assert running.left.text() == "1 device"
    assert running.right.text().startswith("pid "), "its own process in the corner"
    assert "Running since" in running.left.toolTip()
    assert stopped.left.text() == "empty"
    assert stopped.right.text() == "stopped"


async def test_a_class_shows_its_devices(context: AppContext, tokens: Tokens) -> None:
    panel = await _tiles(context, tokens, Scope.CLASSES, "IcePAPMotor")
    assert set(panel.grid.cards) == {"id09/motor/phi", "id09/motor/theta"}
    card = panel.grid.card("id09/motor/phi")
    assert card is not None
    assert card.chip.text() == "ON"
    assert card.subtitle.text() == "IcePAPMotor"
    assert card.left.text() == "IcePAP/id09"


async def test_a_group_of_hosts_shows_host_tiles(
    context: AppContext, tokens: Tokens
) -> None:
    panel = await _tiles(context, tokens, Scope.HOSTS, "Beamline")
    assert set(panel.grid.cards) == {
        "id09-det-01",
        "id09-srv-01",
        "id09-srv-02",
        "id09-vac-01",
    }
    card = panel.grid.card("id09-srv-02")
    assert card is not None
    assert card.chip.text() == "MIXED"


async def test_opening_a_member_follows_what_it_holds(
    context: AppContext, tokens: Tokens
) -> None:
    opened: list[Target] = []
    context.open_target = opened.append

    branches = await _tiles(context, tokens, Scope.DEVICES, "sys")
    branches.open_member("tg_test")
    assert opened[-1].kind is TargetKind.TILES
    assert opened[-1].path == ("DEVICES", "sys", "tg_test")

    leaves = await _tiles(context, tokens, Scope.DEVICES, "sys", "tg_test")
    assert set(leaves.grid.cards) == {"1"}
    leaves.open_member("1")
    assert opened[-1] == Target.device(DeviceName.parse("sys/tg_test/1"))


async def test_a_member_menu_offers_both_views(context: AppContext, tokens: Tokens) -> None:
    panel = await _tiles(context, tokens, Scope.SERVERS, "IcePAP")
    assert labels(panel.member_items("id09")) == [
        "Expand",
        "Open panel",
        "Open tiles",
        "Refresh",
    ]
    devices = await _tiles(context, tokens, Scope.CLASSES, "IcePAPMotor")
    assert labels(devices.member_items("id09/motor/phi")) == ["Open panel", "Refresh"]


async def test_a_branch_that_is_gone_says_so(context: AppContext, tokens: Tokens) -> None:
    panel = await _tiles(context, tokens, Scope.DEVICES, "nowhere")
    assert panel.banner.isVisibleTo(panel)
    assert panel.grid.cards == {}


async def test_large_branches_are_counted_not_inspected(
    context: AppContext, tokens: Tokens, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    from milonga.ui.panels import node_tiles

    monkeypatch.setattr(node_tiles, "MEMBER_LIMIT", 1)
    panel = await _tiles(context, tokens, Scope.DEVICES, "id09")
    card = panel.grid.card("motor")
    assert card is not None
    assert card.chip.text() == ""
    assert card.left.text() == "2 devices"
    assert card.right.text() == "not checked"
    assert "too many to check" in panel.summary.text()
    assert "get_device_state" not in backend.call_log


def test_a_group_tile_summarises_its_members(tokens: Tokens) -> None:
    from milonga.ui.models.tree import NodeKind, TreeNode
    from milonga.ui.panels.node_tiles import group_tile
    from milonga.ui.tiles import Tile

    node = TreeNode(NodeKind.FAMILY, "motor", expandable=True)
    members = [
        Tile(key="a", title="a", category=StateCategory.NOMINAL),
        Tile(key="b", title="b", category=StateCategory.INACTIVE),
    ]
    mixed = group_tile(node, members, word="device")
    assert mixed.chip == "1/2"
    assert mixed.category is StateCategory.INACTIVE, "the worst member colours the group"
    assert mixed.marks == (StateCategory.NOMINAL, StateCategory.INACTIVE)
    assert mixed.footer_left == "2 devices"

    assert group_tile(node, members[:1]).category is StateCategory.NOMINAL
    assert group_tile(node, members[1:]).category is StateCategory.INACTIVE
    faulty = [*members, Tile(key="c", title="c", category=StateCategory.FAULT)]
    assert group_tile(node, faulty).category is StateCategory.FAULT
    assert group_tile(node, members, count_only=True).chip == ""
    assert group_tile(node, []).footer_left == "empty"


def test_a_group_tile_counts_the_leaves_under_its_members() -> None:
    from milonga.ui.models.tree import NodeKind, TreeNode
    from milonga.ui.panels.node_tiles import PENDING, group_tile
    from milonga.ui.tiles import Tile

    node = TreeNode(NodeKind.DOMAIN, "sr", expandable=True)
    families = [Tile(key="di", title="di", category=StateCategory.WARNING)]
    devices = [
        Tile(key="a", title="a", chip="ON", category=StateCategory.NOMINAL),
        Tile(key="b", title="b", chip="FAULT", category=StateCategory.FAULT),
        Tile(key="c", title="c", chip=PENDING),
    ]
    waiting = group_tile(node, families, devices, member_word="family", word="device")
    assert waiting.chip == PENDING
    assert waiting.footer_left == "1 family · 3 devices"
    assert waiting.footer_right == "checking 1"
    assert waiting.marks == (StateCategory.WARNING,)

    done = group_tile(node, families, devices[:2], member_word="family", word="device")
    assert done.chip == "1/2"
    assert done.category is StateCategory.FAULT


def test_a_group_of_unrated_members_has_no_chip() -> None:
    from milonga.ui.models.tree import NodeKind, TreeNode
    from milonga.ui.panels.node_tiles import group_tile
    from milonga.ui.tiles import Tile

    node = TreeNode(NodeKind.OBJECT, "Milonga", expandable=True)
    properties = [Tile(key="HostGroups", title="HostGroups")]
    tile = group_tile(node, properties, word="member")
    assert tile.chip == ""
    assert tile.category is None
    assert tile.footer_left == "1 member"


# ------------------------------------------------------------- device overview


async def _overview(context: AppContext, tokens: Tokens) -> NodeTilesPanel:
    panel = create_panel(context, tokens, Target.device_overview())
    assert isinstance(panel, NodeTilesPanel)
    await panel.idle()
    return panel


async def test_the_device_overview_starts_at_the_domains(
    context: AppContext, tokens: Tokens
) -> None:
    panel = await _overview(context, tokens)
    assert panel.title == "Device Overview"
    assert set(panel.grid.cards) == {"id09", "sys", "tango"}
    id09 = panel.grid.card("id09")
    assert id09 is not None
    assert id09.left.text() == "5 families · 6 devices"
    assert id09.chip.text() == "5/6", "the vacuum gauge is not exported"
    assert len(id09.strip._marks) == 5, "one mark per family"
    summary = panel.summary.text()
    assert "3 domains" in summary
    assert "2 NOT RUNNING" in summary, "the gauge, and the Starter nobody reaches"
    assert "UNKNOWN" not in summary


async def test_the_device_overview_shows_real_states(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    from milonga.core.enums import TangoState

    backend.devices[DeviceName.parse("id09/motor/phi")].state = TangoState.FAULT
    panel = await _overview(context, tokens)
    id09 = panel.grid.card("id09")
    assert id09 is not None
    assert id09.chip.text() == "4/6"
    assert StateCategory.FAULT in id09.strip._marks, "the motor family carries the fault up"
    assert "1 FAULT" in panel.summary.text()
    assert backend.call_log.count("get_device_state") == 14, "only exported devices are asked"


async def test_a_branch_opened_from_the_overview_reuses_its_states(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    await _overview(context, tokens)
    asked = backend.call_log.count("get_device_state")
    family = await _tiles(context, tokens, Scope.DEVICES, "id09", "motor")
    assert set(family.grid.cards) == {"phi", "theta"}
    assert backend.call_log.count("get_device_state") == asked


async def test_refresh_asks_the_devices_again(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    from milonga.core.enums import TangoState

    panel = await _overview(context, tokens)
    backend.devices[DeviceName.parse("sys/tg_test/1")].state = TangoState.ALARM
    panel.refresh()
    await panel.idle()
    sys = panel.grid.card("sys")
    assert sys is not None
    assert sys.chip.text() == "2/3"
    assert "1 ALARM" in panel.summary.text()


async def test_each_tile_shows_as_soon_as_its_device_answers(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    """A device whose host is down takes seconds to fail; it holds up only
    its own tile."""
    import asyncio

    from PySide6.QtWidgets import QApplication

    slow = DeviceName.parse("sys/tg_test/1")
    release = asyncio.Event()
    answer = backend.get_device_state

    async def get_device_state(device: DeviceName):  # type: ignore[no-untyped-def]
        if device == slow:
            await release.wait()
        return await answer(device)

    backend.get_device_state = get_device_state  # type: ignore[method-assign]
    panel = create_panel(context, tokens, Target.tiles("DEVICES", ("sys",)))
    assert isinstance(panel, NodeTilesPanel)

    for _ in range(200):
        await asyncio.sleep(0.01)
        QApplication.processEvents()
        database = panel.grid.card("database")
        if database is not None and database.chip.text() == "1/1":
            break
    else:
        raise AssertionError("the database's tile waited for the slow device")
    tg_test = panel.grid.card("tg_test")
    assert tg_test is not None and tg_test.chip.text() == "…"
    assert "checking 1…" in panel.summary.text()

    release.set()
    await panel.idle()
    assert tg_test.chip.text() == "1/1"
    assert "checking" not in panel.summary.text()


async def test_answers_are_drawn_together_not_one_by_one(
    context: AppContext, tokens: Tokens, monkeypatch: pytest.MonkeyPatch
) -> None:
    renders: list[int] = []
    original = NodeTilesPanel._render

    def counting(self: NodeTilesPanel) -> None:
        renders.append(len(self._described))
        original(self)

    monkeypatch.setattr(NodeTilesPanel, "_render", counting)
    await _overview(context, tokens)
    assert renders[-1] == 15, "the last answer is drawn at once"
    assert len(renders) < 15, "fourteen answers arriving together are not fourteen redraws"


# ------------------------------------------------------------ expanding in place


async def test_a_domain_expands_into_its_families(context: AppContext, tokens: Tokens) -> None:
    panel = await _overview(context, tokens)
    id09 = panel.grid.card("id09")
    assert id09 is not None and id09.expandable
    panel.toggle(("id09",))
    section = panel.grid.section(("id09",))
    assert section is not None
    assert set(section.level.flow.cards) == {"alarm", "det", "icepap", "motor", "vac"}
    assert "id09" not in panel.grid.cards
    assert section.header.chip.text() == "5/6"


async def test_a_family_expands_into_its_devices(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    from milonga.core.enums import TangoState

    backend.devices[DeviceName.parse("id09/motor/phi")].state = TangoState.FAULT
    panel = await _overview(context, tokens)
    panel.toggle(("id09",))
    panel.toggle(("id09", "motor"))
    phi = panel.grid.card(("id09", "motor", "phi"))
    assert phi is not None
    assert phi.chip.text() == "FAULT"
    assert not phi.expandable, "a device is a leaf"
    family = panel.grid.section(("id09", "motor"))
    assert family is not None
    assert family.rail.category is StateCategory.FAULT


async def test_folding_a_branch_remembers_what_was_open_inside(
    context: AppContext, tokens: Tokens
) -> None:
    panel = await _overview(context, tokens)
    panel.toggle(("id09",))
    panel.toggle(("id09", "motor"))
    panel.toggle(("id09",))
    assert panel.grid.section(("id09",)) is None
    panel.toggle(("id09",))
    assert panel.grid.section(("id09", "motor")) is not None


async def test_expansion_survives_a_refresh(context: AppContext, tokens: Tokens) -> None:
    panel = await _overview(context, tokens)
    panel.toggle(("sys",))
    panel.refresh()
    await panel.idle()
    assert panel.grid.section(("sys",)) is not None


async def test_leaves_and_unknown_paths_do_not_expand(context: AppContext, tokens: Tokens) -> None:
    panel = await _tiles(context, tokens, Scope.DEVICES, "id09", "motor")
    panel.toggle(("phi",))
    panel.toggle(("nowhere",))
    assert panel.expanded == frozenset()


async def test_nested_tiles_open_with_their_whole_path(context: AppContext, tokens: Tokens) -> None:
    opened: list[Target] = []
    context.open_target = opened.append
    panel = await _overview(context, tokens)
    panel.activate(("id09", "motor"))
    assert opened[-1] == Target.tiles("DEVICES", ("id09", "motor"))
    panel.activate(("id09", "motor", "phi"))
    assert opened[-1] == Target.device(DeviceName.parse("id09/motor/phi"))


async def test_a_branch_menu_offers_to_expand_and_collapse(
    context: AppContext, tokens: Tokens
) -> None:
    panel = await _overview(context, tokens)
    assert labels(panel.items(("id09",))) == ["Expand", "Open tiles", "Refresh"]
    panel.toggle(("id09",))
    assert labels(panel.items(("id09",)))[0] == "Collapse"
    assert labels(panel.items(("id09", "motor", "phi"))) == ["Open panel", "Refresh"]


async def test_expanding_in_a_large_view_checks_only_that_branch(
    context: AppContext, tokens: Tokens, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    from milonga.ui.panels import node_tiles

    monkeypatch.setattr(node_tiles, "MEMBER_LIMIT", 3)
    panel = await _overview(context, tokens)
    assert "get_device_state" not in backend.call_log
    sys = panel.grid.card("sys")
    assert sys is not None and sys.right.text() == "not checked"

    panel.toggle(("sys",))
    await panel.idle()
    assert backend.call_log.count("get_device_state") == 3
    section = panel.grid.section(("sys",))
    assert section is not None and section.header.chip.text() == "3/3"
    assert "3 ON" in panel.summary.text()

    panel.toggle(("id09",))
    await panel.idle()
    assert backend.call_log.count("get_device_state") == 3, "six devices are too many"


# ------------------------------------------------------- expanding many at once


async def _faulty_overview(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> NodeTilesPanel:
    from milonga.core.enums import TangoState

    backend.devices[DeviceName.parse("id09/motor/phi")].state = TangoState.FAULT
    return await _overview(context, tokens)


async def test_expanding_a_level_opens_the_shallowest_closed_branches(
    context: AppContext, tokens: Tokens
) -> None:
    panel = await _overview(context, tokens)
    panel.expand_level()
    assert panel.expanded == {("id09",), ("sys",), ("tango",)}
    panel.expand_level()
    assert ("id09", "motor") in panel.expanded
    assert ("sys", "tg_test") in panel.expanded
    panel.expand_level()
    assert labels(panel.expand_items())[:2] == ["Expand all", "Expand one more level"]
    assert not entry(panel.expand_items(), "Expand one more level").enabled, "devices are leaves"
    assert not entry(panel.expand_items(), "Expand all").enabled, "nothing left closed"


async def test_expanding_a_level_stops_short_of_too_many_cards(
    context: AppContext, tokens: Tokens, monkeypatch: pytest.MonkeyPatch
) -> None:
    from milonga.ui.panels import node_tiles

    monkeypatch.setattr(node_tiles, "CARD_LIMIT", 5)
    panel = await _overview(context, tokens)
    item = panel.expand_items()[1]
    assert item is not None
    assert item.label == "Expand one more level (too many tiles)"
    assert labels(panel.expand_items())[0] == "Expand all (too many tiles)"
    panel.expand_all()
    assert panel.expanded == frozenset()
    assert not item.enabled
    panel.expand_level()
    assert panel.expanded == frozenset()


async def test_expanding_problems_opens_the_way_to_them_only(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    panel = await _faulty_overview(context, tokens, backend)
    panel.toggle(("sys",))
    panel.expand_problems()
    assert panel.expanded == {
        ("id09",),
        ("id09", "motor"),
        ("id09", "vac"),
        ("tango",),
        ("tango", "admin"),
    }, "the fault, the unexported gauge and the Starter that does not answer"
    phi = panel.grid.card(("id09", "motor", "phi"))
    assert phi is not None and phi.chip.text() == "FAULT"


async def test_collapse_all_folds_everything(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    panel = await _faulty_overview(context, tokens, backend)
    assert not entry(panel.expand_items(), "Collapse all").enabled
    panel.expand_problems()
    assert entry(panel.expand_items(), "Collapse all").enabled
    panel.collapse_all()
    assert panel.expanded == frozenset()
    assert set(panel.grid.cards) == {"id09", "sys", "tango"}


async def test_problems_only_hides_what_is_fine_at_every_depth(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    panel = await _faulty_overview(context, tokens, backend)
    panel.toggle(("id09",))
    panel.problems_box.setChecked(True)
    assert panel.problems_only
    assert set(panel.grid.cards) == {"tango"}, "sys is all fine; id09 is open"
    section = panel.grid.section(("id09",))
    assert section is not None
    assert set(section.level.flow.cards) == {"motor", "vac"}
    assert "1 fine, hidden" in panel.summary.text()

    panel.problems_box.setChecked(False)
    assert set(panel.grid.cards) == {"sys", "tango"}


async def test_problems_only_keeps_what_is_still_being_checked(
    context: AppContext, tokens: Tokens, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    from milonga.ui.panels import node_tiles

    monkeypatch.setattr(node_tiles, "MEMBER_LIMIT", 3)
    panel = await _overview(context, tokens)
    panel.set_problems_only(True)
    assert panel.problems_box.isChecked()
    assert set(panel.grid.cards) == {"id09", "sys", "tango"}, "nothing checked, nothing hidden"
    panel.toggle(("sys",))
    await panel.idle()
    assert panel.grid.section(("sys",)) is None, "sys turned out fine"


async def test_a_view_without_problems_says_so(context: AppContext, tokens: Tokens) -> None:
    panel = await _tiles(context, tokens, Scope.DEVICES, "sys")
    panel.set_problems_only(True)
    assert panel.grid.cards == {}
    assert "no problems" in panel.summary.text()
    assert not entry(panel.expand_items(), "Expand problems").enabled


# ------------------------------------------------------- running or not, truly


async def test_a_device_of_a_killed_server_is_not_running(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    backend.stop_server("TangoTest/test", hard=True)
    panel = await _tiles(context, tokens, Scope.DEVICES, "sys", "tg_test")
    card = panel.grid.card("1")
    assert card is not None
    assert card.chip.text() == "NOT RUNNING"
    assert card.right.text() == "stale export", "not the PID of a process that is gone"
    assert "without unexporting" in card.left.toolTip()


async def test_a_cleanly_stopped_device_is_not_running_and_not_exported(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    backend.stop_server("TangoTest/test")
    panel = await _tiles(context, tokens, Scope.DEVICES, "sys", "tg_test")
    card = panel.grid.card("1")
    assert card is not None
    assert card.chip.text() == "NOT RUNNING"
    assert card.right.text() == "not exported"


async def test_unknown_is_kept_for_a_device_that_says_so(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    from milonga.core.enums import TangoState

    backend.devices[DeviceName.parse("sys/tg_test/1")].state = TangoState.UNKNOWN
    panel = await _tiles(context, tokens, Scope.DEVICES, "sys", "tg_test")
    card = panel.grid.card("1")
    assert card is not None
    assert card.chip.text() == "UNKNOWN"
    assert card.right.text().startswith("pid ")


async def test_a_device_that_does_not_answer_says_so(
    context: AppContext, tokens: Tokens, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    from milonga.core.errors import RequestTimeout

    async def hung(device: DeviceName) -> None:
        raise RequestTimeout(f"{device} timed out")

    monkeypatch.setattr(backend, "get_device_state", hung)
    panel = await _tiles(context, tokens, Scope.DEVICES, "sys", "tg_test")
    card = panel.grid.card("1")
    assert card is not None
    assert card.chip.text() == "NO ANSWER"
    assert "timed out" in card.left.toolTip()


async def test_a_killed_server_tile_is_stopped(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    backend.stop_server("IcePAP/id09", hard=True)
    panel = await _tiles(context, tokens, Scope.SERVERS, "IcePAP")
    card = panel.grid.card("id09")
    assert card is not None
    assert card.chip.text() == "0/3"
    assert card.right.text() == "stale export"


# ------------------------------------------------------------- server tiles


async def test_a_server_tile_marks_each_device_and_expands_into_them(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    from milonga.core.enums import TangoState

    backend.devices[DeviceName.parse("id09/motor/phi")].state = TangoState.FAULT
    panel = await _tiles(context, tokens, Scope.SERVERS, "IcePAP")
    card = panel.grid.card("id09")
    assert card is not None
    assert card.chip.text() == "2/3"
    assert card.strip._marks.count(StateCategory.FAULT) == 1
    assert card.subtitle.text() == "id09-srv-02 · L2"
    panel.toggle(("id09",))
    phi = panel.grid.card(("id09", "id09/motor/phi"))
    assert phi is not None and phi.chip.text() == "FAULT"


async def test_a_running_server_with_a_faulty_device_is_a_problem(
    context: AppContext, tokens: Tokens, backend: FakeBackend
) -> None:
    from milonga.core.enums import TangoState

    backend.devices[DeviceName.parse("id09/motor/phi")].state = TangoState.FAULT
    panel = await _tiles(context, tokens, Scope.SERVERS, "IcePAP")
    panel.set_problems_only(True)
    assert set(panel.grid.cards) == {"id09"}
    assert panel.problem_paths() == [("id09",)]


async def test_a_host_shows_its_servers_with_their_devices(
    context: AppContext, tokens: Tokens
) -> None:
    panel = create_panel(context, tokens, Target.host_devices("Beamline", "id09-srv-02"))
    assert isinstance(panel, NodeTilesPanel)
    await panel.idle()
    icepap = panel.grid.card("IcePAP/id09")
    assert icepap is not None
    assert icepap.chip.text() == "3/3"
    assert icepap.right.text().startswith("pid ")
    assert "servers" in panel.summary.text() and "devices" in panel.summary.text()


async def test_a_servers_devices_open_from_its_name(context: AppContext, tokens: Tokens) -> None:
    from milonga.core.names import ServerName

    panel = create_panel(
        context, tokens, Target.server_devices(ServerName.parse("IcePAP/id09"))
    )
    assert isinstance(panel, NodeTilesPanel)
    await panel.idle()
    assert set(panel.grid.cards) == {"id09/icepap/ctrl", "id09/motor/phi", "id09/motor/theta"}


async def test_the_summary_gets_the_room_beside_the_controls(
    context: AppContext, tokens: Tokens, qtbot
) -> None:
    panel = await _overview(context, tokens)
    qtbot.addWidget(panel)
    panel.resize(1000, 600)
    panel.show()
    qtbot.waitUntil(lambda: panel.summary.width() > 300)


async def test_the_path_above_a_branch_leads_back_up(context: AppContext, tokens: Tokens) -> None:
    opened: list[Target] = []
    context.open_target = opened.append
    panel = await _tiles(context, tokens, Scope.DEVICES, "id09", "motor")
    path = panel.header.path
    assert path.plain() == "Device Overview ▸ id09 ▸ ", "read before the name: motor"
    layout = panel.header.layout()
    assert layout is not None
    assert layout.indexOf(path) < layout.indexOf(panel.header.name)
    assert panel.header.name.text() == "motor"
    assert panel.header.context.plain() == ""
    path.follow("id09")
    assert opened[-1] == Target.tiles("DEVICES", ("id09",))
    path.follow("Device Overview")
    assert opened[-1] == Target.device_overview()

    servers = await _tiles(context, tokens, Scope.SERVERS, "IcePAP")
    assert servers.header.path.links() == ["Servers"]
    overview = await _overview(context, tokens)
    assert overview.header.path.isHidden(), "the top has nowhere further up"
    assert overview.header.context.plain() == context.tango_host


async def test_expand_all_opens_every_depth_at_once(context: AppContext, tokens: Tokens) -> None:
    panel = await _overview(context, tokens)
    assert entry(panel.expand_items(), "Expand all").enabled
    panel.expand_all()
    assert panel.expanded == {
        ("id09",),
        *{("id09", family) for family in ("alarm", "det", "icepap", "motor", "vac")},
        ("sys",),
        *{("sys", family) for family in ("access_control", "database", "tg_test")},
        ("tango",),
        ("tango", "admin"),
    }
    phi = panel.grid.card(("id09", "motor", "phi"))
    assert phi is not None and phi.chip.text() == "ON"
    assert not entry(panel.expand_items(), "Expand all").enabled
