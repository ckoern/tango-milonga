"""Tiles: a grid of cards, one per object, that says how each one is.

The host overview is one of these; so is the view behind double-clicking a
branch of a tree.

A :class:`TileTree` goes one step further: a tile that holds others can be
expanded in place. It becomes a full-width section — a header bar that keeps
the tile's summary, with the members as tiles of their own below it — and a
member can be expanded the same way. Collapsed tiles stay packed in the grid;
expanded ones follow it, so opening one never moves its neighbours around.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TypeAlias

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QContextMenuEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from milonga.core.enums import StateCategory
from milonga.ui.theme import Tokens, category_color, mono_font, set_role
from milonga.ui.widgets import ElidedLabel, StateChip

CARD_WIDTH = 300
CARD_GAP = 10
TICK_WIDTH = 8
TICK_GAP = 2
TICK_HEIGHT = 15
MAX_MARKS = 60
RAIL_WIDTH = 3

COLLAPSED = "▸"
EXPANDED = "▾"

TilePath: TypeAlias = tuple[str, ...]
"""The keys from the top of a tree down to one tile."""


@dataclass(frozen=True, slots=True)
class Tile:
    """What one card shows. ``key`` identifies it across refreshes."""

    key: str
    title: str
    subtitle: str = ""
    chip: str = ""
    category: StateCategory | None = None
    marks: tuple[StateCategory, ...] = field(default_factory=tuple)
    footer_left: str = ""
    footer_right: str = ""
    tooltip: str = ""
    alert: bool = False
    expandable: bool = False
    small_footer: bool = False
    """The left footer in the smaller type, for a name that is context, such as
    a device's server."""


@dataclass(frozen=True, slots=True)
class TileNode:
    """A tile in a tree; ``children`` matter only while it is expanded."""

    tile: Tile
    expanded: bool = False
    children: tuple["TileNode", ...] = ()

    @property
    def open(self) -> bool:
        return self.expanded and self.tile.expandable


class MarkStrip(QWidget):
    """One tick per member, coloured by its state."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._marks: tuple[StateCategory, ...] = ()
        self.setMinimumHeight(TICK_HEIGHT)

    def set_marks(self, marks: Sequence[StateCategory]) -> None:
        self._marks = tuple(marks[:MAX_MARKS])
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(len(self._marks) * (TICK_WIDTH + TICK_GAP), TICK_HEIGHT)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(Qt.PenStyle.NoPen)
        x = 0
        for mark in self._marks:
            painter.setBrush(category_color(self._tokens, mark))
            painter.drawRoundedRect(x, 0, TICK_WIDTH, TICK_HEIGHT, 2, 2)
            x += TICK_WIDTH + TICK_GAP
            if x > self.width():
                break
        painter.end()


def _expander(parent: QWidget) -> QToolButton:
    button = QToolButton(parent)
    button.setObjectName("tileExpand")
    button.setText(COLLAPSED)
    button.setAutoRaise(True)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return button


class TileCard(QFrame):
    activated = Signal(str)
    menuRequested = Signal(str, QPoint)
    expandRequested = Signal(str)

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._key = ""
        self._expandable = False
        self.setObjectName("hostCard")
        self.expander = _expander(self)
        self.expander.setToolTip("Expand in place")
        self.expander.clicked.connect(self._expand)
        self.expander.setVisible(False)
        self.title = ElidedLabel(self)
        font = mono_font()
        font.setBold(True)
        self.title.setFont(font)
        self.chip = StateChip(tokens, self)
        self.subtitle = ElidedLabel(self)
        set_role(self.subtitle, "role", "muted")
        self.strip = MarkStrip(tokens, self)
        self.left = ElidedLabel(self)
        set_role(self.left, "role", "muted")
        self.right = QLabel(self)
        set_role(self.right, "role", "muted")

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        top.addWidget(self.expander)
        top.addWidget(self.title, 1)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        head.addWidget(self.subtitle, 1)
        head.addWidget(self.chip)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)
        footer.addWidget(self.left, 1)
        footer.addWidget(self.right)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 10, 11, 10)
        layout.setSpacing(7)
        layout.addLayout(top)
        layout.addLayout(head)
        layout.addWidget(self.strip)
        layout.addLayout(footer)

    @property
    def key(self) -> str:
        return self._key

    @property
    def expandable(self) -> bool:
        return self._expandable

    def set_tile(self, tile: Tile) -> None:
        self._key = tile.key
        self._expandable = tile.expandable
        self.expander.setVisible(tile.expandable)
        self.title.setText(tile.title)
        self.title.setToolTip(tile.tooltip or tile.title)
        self.subtitle.setText(tile.subtitle or "—")
        self.chip.setVisible(bool(tile.chip))
        if tile.chip:
            self.chip.set_state(tile.chip, tile.category or StateCategory.UNKNOWN)
        else:
            self.chip.setText("")
        self.strip.set_marks(tile.marks)
        self.strip.setVisible(bool(tile.marks))
        self.left.setText(tile.footer_left)
        self.left.setToolTip(tile.tooltip)
        if (self.left.property("textSize") == "small") != tile.small_footer:
            set_role(self.left, "textSize", "small" if tile.small_footer else "")
        self.right.setText(tile.footer_right)
        set_role(self, "alert", "true" if tile.alert else "false")

    def _expand(self) -> None:
        if self._key and self._expandable:
            self.expandRequested.emit(self._key)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if self._key:
            self.menuRequested.emit(self._key, event.pos())

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        super().mouseDoubleClickEvent(event)
        if self._key:
            self.activated.emit(self._key)


class TileFlow(QWidget):
    """Cards in rows that reflow to the width this widget is given.

    It asks for no width of its own, so it can sit in a narrower section of a
    tree and still shrink with the window; its height follows the rows.
    """

    activated = Signal(str)
    menuRequested = Signal(str, QPoint)
    expandRequested = Signal(str)

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._cards: dict[str, TileCard] = {}
        self._order: list[str] = []
        self._columns = 0
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(CARD_GAP)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    @property
    def cards(self) -> dict[str, TileCard]:
        return self._cards

    def card(self, key: str) -> TileCard | None:
        return self._cards.get(key)

    def set_tiles(self, tiles: Sequence[Tile]) -> None:
        wanted = [tile.key for tile in tiles]
        for key in list(self._cards):
            if key not in wanted:
                card = self._cards.pop(key)
                card.setParent(None)
                card.deleteLater()
        for tile in tiles:
            self._card(tile.key).set_tile(tile)
        if wanted != self._order:
            self._order = wanted
            self._reflow(force=True)

    def update_tile(self, tile: Tile) -> None:
        known = tile.key in self._cards
        self._card(tile.key).set_tile(tile)
        if not known:
            self._order.append(tile.key)
            self._reflow(force=True)

    def _card(self, key: str) -> TileCard:
        card = self._cards.get(key)
        if card is None:
            card = TileCard(self._tokens, self)
            card.setFixedWidth(CARD_WIDTH)
            card.activated.connect(self.activated)
            card.menuRequested.connect(self.menuRequested)
            card.expandRequested.connect(self.expandRequested)
            self._cards[key] = card
        return card

    def columns_for(self, width: int) -> int:
        return max(1, (width + CARD_GAP) // (CARD_WIDTH + CARD_GAP))

    def _reflow(self, *, force: bool = False) -> None:
        columns = self.columns_for(self.width() or CARD_WIDTH)
        if columns == self._columns and not force:
            return
        self._columns = columns
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(self)
        for position, key in enumerate(self._order):
            card = self._cards[key]
            self.grid.addWidget(card, position // columns, position % columns)
            card.show()
        self.updateGeometry()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._reflow()


class TileGrid(QScrollArea):
    """One flow of cards in a scroll area: tiles without depth."""

    activated = Signal(str)
    menuRequested = Signal(str, QPoint)
    """Key, and the point in that card."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.flow = TileFlow(tokens)
        self.flow.activated.connect(self.activated)
        self.flow.menuRequested.connect(self.menuRequested)
        self.setWidget(_top_aligned(self.flow))
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)

    @property
    def cards(self) -> dict[str, TileCard]:
        return self.flow.cards

    def card(self, key: str) -> TileCard | None:
        return self.flow.card(key)

    def set_tiles(self, tiles: Sequence[Tile]) -> None:
        self.flow.set_tiles(tiles)

    def update_tile(self, tile: Tile) -> None:
        self.flow.update_tile(tile)


def _top_aligned(widget: QWidget) -> QWidget:
    canvas = QWidget()
    layout = QVBoxLayout(canvas)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(widget)
    layout.addStretch(1)
    return canvas


# --------------------------------------------------------------------- the tree


class Rail(QWidget):
    """The coloured line down the left of a section: the worst state inside."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self.category: StateCategory | None = None
        self.setFixedWidth(RAIL_WIDTH)

    def set_category(self, category: StateCategory | None) -> None:
        self.category = category
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(category_color(self._tokens, self.category or StateCategory.UNKNOWN))
        painter.drawRoundedRect(0, 0, self.width(), self.height(), 1, 1)
        painter.end()


class SectionHeader(QFrame):
    """An expanded tile, pressed flat into one line. A click collapses it."""

    collapseRequested = Signal()
    menuRequested = Signal(QPoint)

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("tileSection")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expander = _expander(self)
        self.expander.setText(EXPANDED)
        self.expander.setToolTip("Collapse")
        self.expander.clicked.connect(self.collapseRequested)
        self.title = QLabel(self)
        font = mono_font()
        font.setBold(True)
        self.title.setFont(font)
        self.subtitle = QLabel(self)
        set_role(self.subtitle, "role", "muted")
        self.strip = MarkStrip(tokens, self)
        self.summary = ElidedLabel(self)
        set_role(self.summary, "role", "muted")
        self.chip = StateChip(tokens, self)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 5, 10, 5)
        layout.setSpacing(10)
        layout.addWidget(self.expander)
        layout.addWidget(self.title)
        layout.addWidget(self.subtitle)
        layout.addWidget(self.strip)
        layout.addWidget(self.summary, 1)
        layout.addWidget(self.chip)

    def set_tile(self, tile: Tile) -> None:
        self.title.setText(tile.title)
        self.setToolTip(tile.tooltip or tile.title)
        self.subtitle.setText(tile.subtitle)
        self.strip.set_marks(tile.marks)
        self.strip.setVisible(bool(tile.marks))
        self.summary.setText(
            " · ".join(part for part in (tile.footer_left, tile.footer_right) if part)
        )
        self.chip.setVisible(bool(tile.chip))
        if tile.chip:
            self.chip.set_state(tile.chip, tile.category or StateCategory.UNKNOWN)
        set_role(self, "alert", "true" if tile.alert else "false")

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if event.button() is Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.collapseRequested.emit()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self.menuRequested.emit(event.pos())


class TileSection(QWidget):
    """An expanded tile: its header, and its members one level down."""

    def __init__(
        self, tokens: Tokens, tree: "TileTree", path: TilePath, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.path = path
        self.header = SectionHeader(tokens, self)
        self.header.collapseRequested.connect(lambda: tree.request_toggle(path))
        self.header.menuRequested.connect(
            lambda point: tree.menuRequested.emit(path, self.header, point)
        )
        self.rail = Rail(tokens, self)
        self.level = TileLevel(tokens, tree, path, self)

        body = QHBoxLayout()
        body.setContentsMargins(6, 0, 0, 0)
        body.setSpacing(10)
        body.addWidget(self.rail)
        body.addWidget(self.level, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(CARD_GAP)
        layout.addWidget(self.header)
        layout.addLayout(body)

    def set_node(self, node: TileNode) -> None:
        self.header.set_tile(node.tile)
        self.rail.set_category(node.tile.category)
        self.level.set_nodes(node.children)


class TileLevel(QWidget):
    """The members of one branch: collapsed ones packed, expanded ones after."""

    def __init__(
        self, tokens: Tokens, tree: "TileTree", path: TilePath, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._tree = tree
        self.path = path
        self.sections: dict[str, TileSection] = {}
        self.flow = TileFlow(tokens, self)
        self.flow.activated.connect(lambda key: tree.activated.emit((*path, key)))
        self.flow.expandRequested.connect(lambda key: tree.request_toggle((*path, key)))
        self.flow.menuRequested.connect(
            lambda key, point: tree.menuRequested.emit(
                (*path, key), self.flow.card(key), point
            )
        )
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(CARD_GAP)
        self._layout.addWidget(self.flow)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_nodes(self, nodes: Sequence[TileNode]) -> None:
        packed = [node.tile for node in nodes if not node.open]
        opened = [node for node in nodes if node.open]
        self.flow.set_tiles(packed)
        self.flow.setVisible(bool(packed))
        keys = {node.tile.key for node in opened}
        for key in list(self.sections):
            if key not in keys:
                gone = self.sections.pop(key)
                gone.setParent(None)
                gone.deleteLater()
        for position, node in enumerate(opened, start=1):
            key = node.tile.key
            section = self.sections.get(key)
            if section is None:
                section = TileSection(self._tokens, self._tree, (*self.path, key), self)
                self.sections[key] = section
            if self._layout.indexOf(section) != position:
                self._layout.removeWidget(section)
                self._layout.insertWidget(position, section)
            section.set_node(node)
            section.show()


class TileTree(QScrollArea):
    """Tiles that open in place, one scroll area for every depth.

    Signals carry the path to a tile. Expanding and collapsing are only
    *requested* here: whoever owns the data decides, and answers with
    :meth:`set_nodes`.
    """

    activated = Signal(object)
    toggled = Signal(object)
    menuRequested = Signal(object, object, QPoint)
    """Path, the widget the point is in (a card or a section header), point."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.root = TileLevel(tokens, self, ())
        self.setWidget(_top_aligned(self.root))
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)

    def set_nodes(self, nodes: Sequence[TileNode]) -> None:
        self.root.set_nodes(nodes)

    def request_toggle(self, path: TilePath) -> None:
        """After the event that asked: the widget that asked may be replaced."""
        QTimer.singleShot(0, lambda: self.toggled.emit(path))

    @property
    def cards(self) -> dict[str, TileCard]:
        """The collapsed cards at the top level."""
        return self.root.flow.cards

    def card(self, key: str | TilePath) -> TileCard | None:
        path = (key,) if isinstance(key, str) else key
        level = self.level(path[:-1])
        return level.flow.card(path[-1]) if level is not None and path else None

    def section(self, path: TilePath) -> TileSection | None:
        level = self.level(path[:-1])
        return level.sections.get(path[-1]) if level is not None and path else None

    def level(self, path: TilePath) -> TileLevel | None:
        level = self.root
        for key in path:
            found = level.sections.get(key)
            if found is None:
                return None
            level = found.level
        return level
