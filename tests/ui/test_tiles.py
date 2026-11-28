"""Tiles that expand in place."""

from PySide6.QtCore import QPoint, Qt
from pytestqt.qtbot import QtBot

from milonga.core.enums import StateCategory
from milonga.ui.theme import Tokens
from milonga.ui.tiles import (
    CARD_GAP,
    CARD_WIDTH,
    Tile,
    TileFlow,
    TileGrid,
    TileNode,
    TileTree,
)


def _tile(key: str, *, expandable: bool = False, category: StateCategory | None = None) -> Tile:
    return Tile(key=key, title=key, chip="ON", category=category, expandable=expandable)


def _forest(*, sr: bool = False, di: bool = False) -> list[TileNode]:
    devices = (TileNode(_tile("dcct-01")), TileNode(_tile("dcct-02")))
    families = (
        TileNode(_tile("bpm", expandable=True)),
        TileNode(_tile("di", expandable=True), expanded=di, children=devices),
    )
    return [
        TileNode(_tile("id09", expandable=True)),
        TileNode(
            _tile("sr", expandable=True, category=StateCategory.FAULT),
            expanded=sr,
            children=families,
        ),
        TileNode(_tile("sys", expandable=True)),
    ]


def test_an_expanded_tile_becomes_a_section_after_the_packed_ones(tokens: Tokens) -> None:
    tree = TileTree(tokens)
    tree.set_nodes(_forest(sr=True))
    assert set(tree.cards) == {"id09", "sys"}, "the expanded tile leaves the grid"
    section = tree.section(("sr",))
    assert section is not None
    assert section.header.title.text() == "sr"
    assert section.rail.category is StateCategory.FAULT
    assert set(section.level.flow.cards) == {"bpm", "di"}
    layout = tree.root.layout()
    assert layout is not None and layout.indexOf(section) == 1, "right after the grid"


def test_sections_nest(tokens: Tokens) -> None:
    tree = TileTree(tokens)
    tree.set_nodes(_forest(sr=True, di=True))
    assert tree.section(("sr", "di")) is not None
    card = tree.card(("sr", "di", "dcct-02"))
    assert card is not None and card.chip.text() == "ON"


def test_collapsing_puts_the_tile_back(tokens: Tokens) -> None:
    tree = TileTree(tokens)
    tree.set_nodes(_forest(sr=True, di=True))
    kept = tree.card("id09")
    tree.set_nodes(_forest())
    assert tree.section(("sr",)) is None
    assert set(tree.cards) == {"id09", "sr", "sys"}
    assert tree.card("id09") is kept, "cards are reused, not rebuilt"


def test_only_expandable_tiles_show_the_expander(tokens: Tokens) -> None:
    tree = TileTree(tokens)
    tree.set_nodes([TileNode(_tile("leaf")), TileNode(_tile("branch", expandable=True))])
    leaf, branch = tree.card("leaf"), tree.card("branch")
    assert leaf is not None and branch is not None
    assert leaf.expander.isHidden()
    assert not branch.expander.isHidden()


def test_the_expander_asks_for_the_path(tokens: Tokens, qtbot: QtBot) -> None:
    tree = TileTree(tokens)
    tree.set_nodes(_forest(sr=True))
    asked: list[tuple[str, ...]] = []
    tree.toggled.connect(asked.append)
    section = tree.section(("sr",))
    assert section is not None
    card = section.level.flow.card("di")
    assert card is not None
    card.expander.click()
    assert asked == [], "asked after the click, not during it"
    qtbot.waitUntil(lambda: asked == [("sr", "di")])


def test_clicking_a_section_header_collapses_it(tokens: Tokens, qtbot: QtBot) -> None:
    tree = TileTree(tokens)
    tree.set_nodes(_forest(sr=True))
    asked: list[tuple[str, ...]] = []
    tree.toggled.connect(asked.append)
    section = tree.section(("sr",))
    assert section is not None
    qtbot.mouseClick(section.header, Qt.MouseButton.LeftButton, pos=QPoint(40, 8))
    qtbot.waitUntil(lambda: asked == [("sr",)])


def test_double_click_and_menu_carry_the_path(tokens: Tokens) -> None:
    tree = TileTree(tokens)
    tree.set_nodes(_forest(sr=True))
    opened: list[tuple[str, ...]] = []
    menus: list[tuple[tuple[str, ...], object]] = []
    tree.activated.connect(opened.append)
    tree.menuRequested.connect(lambda path, widget, _point: menus.append((path, widget)))
    section = tree.section(("sr",))
    assert section is not None
    card = section.level.flow.card("bpm")
    assert card is not None
    card.activated.emit("bpm")
    card.menuRequested.emit("bpm", QPoint(1, 1))
    section.header.menuRequested.emit(QPoint(1, 1))
    assert opened == [("sr", "bpm")]
    assert menus == [(("sr", "bpm"), card), (("sr",), section.header)]


def test_a_flow_reflows_to_its_width(tokens: Tokens, qtbot: QtBot) -> None:
    flow = TileFlow(tokens)
    qtbot.addWidget(flow)
    flow.set_tiles([_tile(str(index)) for index in range(5)])
    flow.resize(3 * CARD_WIDTH + 2 * CARD_GAP, 400)
    flow.show()

    def position(key: str) -> tuple[int, int]:
        card = flow.card(key)
        assert card is not None
        row, column, _rows, _columns = flow.grid.getItemPosition(flow.grid.indexOf(card))
        return row, column

    qtbot.waitUntil(lambda: position("2") == (0, 2))
    flow.resize(CARD_WIDTH + 40, 400)
    qtbot.waitUntil(lambda: position("1") == (1, 0))


def test_a_grid_keeps_its_flat_interface(tokens: Tokens) -> None:
    grid = TileGrid(tokens)
    grid.set_tiles([_tile("a"), _tile("b")])
    grid.update_tile(Tile(key="c", title="c"))
    assert list(grid.cards) == ["a", "b", "c"]


def test_a_long_class_name_gives_way_to_the_chip(tokens: Tokens, qtbot: QtBot) -> None:
    flow = TileFlow(tokens)
    qtbot.addWidget(flow)
    flow.set_tiles(
        [
            Tile(
                key="1",
                title="1",
                subtitle="TangoAccessControlWithAVeryLongName",
                chip="NOT RUNNING",
                category=StateCategory.INACTIVE,
                footer_left="TangoAccessControl/1",
                footer_right="not exported",
            )
        ]
    )
    flow.resize(CARD_WIDTH + 20, 200)
    flow.show()
    card = flow.card("1")
    assert card is not None
    qtbot.waitExposed(card)
    assert card.chip.width() >= card.chip.sizeHint().width(), "the chip is never cut"
    assert card.right.width() >= card.right.sizeHint().width()
    assert card.subtitle.displayed().endswith("…")
    qtbot.waitUntil(lambda: card.subtitle.toolTip() == "TangoAccessControlWithAVeryLongName")
    assert card.subtitle.geometry().right() < card.chip.geometry().left()


def test_a_device_tile_sets_its_server_in_smaller_type(tokens: Tokens, qtbot: QtBot) -> None:
    from milonga.ui.theme import FONT_PT, SMALL_FONT_PT

    flow = TileFlow(tokens)
    qtbot.addWidget(flow)
    flow.set_tiles(
        [
            Tile(key="device", title="device", footer_left="TangoTest/test", small_footer=True),
            Tile(key="host", title="host", footer_left="4 running"),
        ]
    )
    flow.show()
    device, host = flow.card("device"), flow.card("host")
    assert device is not None and host is not None
    qtbot.waitExposed(device)
    assert device.left.font().pointSizeF() == SMALL_FONT_PT
    assert host.left.font().pointSizeF() == FONT_PT
    assert device.width() == CARD_WIDTH == 300
