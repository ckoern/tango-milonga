"""The children of one branch of a tree, as tiles.

Double-clicking a branch asks what is in it and how each member is: the
families of a domain, the instances of a server, the devices of a class. With
no branch given, the tiles start at the scope's roots — the Device Overview is
the device tree seen that way.

Loading happens in two passes. The first walks the database down to the
leaves (devices, servers, hosts) and shows every tile at once, with its
counts and a pending chip. The second asks the leaves how they are, a chunk at
a time, and each answer updates the tiles above it — so a large system shows
its shape immediately and fills in its states as they arrive.
"""

import asyncio
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from milonga.core.enums import StateCategory
from milonga.core.errors import ErrorReport, ObjectNotFound
from milonga.core.model import DeviceSnapshot, HostSnapshot
from milonga.core.names import DeviceName, ServerName
from milonga.core.services.diagnostics import Diagnostics, ServerDetail, format_uptime
from milonga.core.services.inventory import STATE_MAX_AGE
from milonga.core.tasks import gather_limited
from milonga.ui.context import AppContext, Target
from milonga.ui.menus import SEPARATOR, MenuEntry, MenuItems, popup
from milonga.ui.models.tree import NodeKind, TreeNode
from milonga.ui.navigator import Scope, ScopeLoader, target_of
from milonga.ui.panels.base import Panel
from milonga.ui.panels.overview import host_tile
from milonga.ui.theme import Tokens, device_state_category
from milonga.ui.tiles import Tile, TileGrid


def counted(amount: int, word: str) -> str:
    """``1 family`` / ``3 families``, for the node kinds shown on the tiles."""
    if amount == 1:
        return f"{amount} {word}"
    plural = f"{word[:-1]}ies" if word.endswith("y") else f"{word}s"
    return f"{amount} {plural}"


MEMBER_LIMIT = 5000
"""Above this many leaves, a branch is counted rather than looked at: asking
every device of a whole site how it is would be a flood of calls."""

CHUNK = 32
"""Leaves asked per round; each round updates the tiles once."""

PENDING = "…"

LEAF_WORDS: dict[NodeKind, str] = {
    NodeKind.DEVICE: "device",
    NodeKind.SERVER: "server",
    NodeKind.HOST: "host",
}
"""Kinds that are described by asking them, not by what they contain."""


SEVERITY: tuple[StateCategory, ...] = (
    StateCategory.NOMINAL,
    StateCategory.BUSY,
    StateCategory.INACTIVE,
    StateCategory.UNKNOWN,
    StateCategory.WARNING,
    StateCategory.FAULT,
)
"""Mildest first. A branch takes the colour of the worst leaf under it, so one
faulty device is visible from the domain it sits in."""


def worst(categories: Sequence[StateCategory]) -> StateCategory:
    return max(categories, key=SEVERITY.index)


def is_group(node: TreeNode) -> bool:
    return node.expandable and node.kind not in LEAF_WORDS


def device_tile(snapshot: DeviceSnapshot, label: str) -> Tile:
    exported = snapshot.info.exported
    return Tile(
        key=label,
        title=label,
        subtitle=snapshot.info.class_name or "—",
        chip=snapshot.state.state.value if exported else "NOT EXPORTED",
        category=(
            device_state_category(snapshot.state.state)
            if exported
            else StateCategory.INACTIVE
        ),
        footer_left=str(snapshot.info.server),
        footer_right=f"pid {snapshot.info.pid}" if snapshot.info.pid else "",
        tooltip=str(snapshot.name),
        alert=snapshot.error is not None,
    )


def server_tile(detail: ServerDetail, node: TreeNode) -> Tile:
    return Tile(
        key=node.label,
        title=node.label,
        subtitle=node.detail or "—",
        chip="RUNNING" if detail.running else "STOPPED",
        category=StateCategory.NOMINAL if detail.running else StateCategory.FAULT,
        footer_left=f"pid {detail.pid}" if detail.pid else "not running",
        footer_right=format_uptime(detail.uptime()) if detail.running else "",
        tooltip=str(detail.name),
    )


def pending_tile(node: TreeNode, chip: str = PENDING) -> Tile:
    """A leaf whose state has not arrived, or will not be asked for."""
    return Tile(
        key=node.label,
        title=node.label,
        subtitle=node.detail or node.kind.value,
        chip=chip,
        tooltip=node.tooltip or node.label,
    )


def plain_tile(node: TreeNode) -> Tile:
    return Tile(
        key=node.label,
        title=node.label,
        subtitle=node.kind.value,
        footer_left=node.detail,
        tooltip=node.tooltip or node.label,
    )


def is_pending(tile: Tile) -> bool:
    return tile.chip == PENDING


@dataclass(slots=True)
class Branch:
    """A node with everything below it, as far as the walk went."""

    node: TreeNode
    children: list["Branch"] = field(default_factory=list)

    def leaves(self) -> Iterator[TreeNode]:
        if not is_group(self.node):
            yield self.node
            return
        for child in self.children:
            yield from child.leaves()


def leaf_word(leaves: Sequence[TreeNode]) -> str:
    kinds = {leaf.kind for leaf in leaves}
    if len(kinds) == 1:
        return LEAF_WORDS.get(next(iter(kinds)), "member")
    return "member"


def group_tile(
    node: TreeNode,
    members: Sequence[Tile],
    leaves: Sequence[Tile] | None = None,
    *,
    member_word: str | None = None,
    word: str = "member",
    count_only: bool = False,
) -> Tile:
    """A branch: how many members it has, and how the leaves under it are.

    ``members`` are the tiles directly inside it, one mark each; ``leaves``
    are the tiles at the bottom of it, which the chip counts — the members
    themselves when it holds leaves directly, in which case ``member_word``
    stays ``None``.
    """
    leaves = members if leaves is None else leaves
    if not leaves:
        return Tile(
            key=node.label,
            title=node.label,
            subtitle=node.kind.value,
            footer_left="empty",
            tooltip=node.tooltip or node.label,
        )
    if member_word is None:
        footer = counted(len(leaves), word)
    else:
        footer = f"{counted(len(members), member_word)} · {counted(len(leaves), word)}"
    if count_only:
        return Tile(
            key=node.label,
            title=node.label,
            subtitle=node.kind.value,
            footer_left=footer,
            footer_right="not checked",
            tooltip=node.tooltip or node.label,
        )
    known = [tile for tile in leaves if not is_pending(tile)]
    if len(known) == len(leaves) and all(tile.category is None for tile in known):
        return Tile(
            key=node.label,
            title=node.label,
            subtitle=node.kind.value,
            footer_left=footer,
            tooltip=node.tooltip or node.label,
        )
    good = sum(1 for tile in known if tile.category is StateCategory.NOMINAL)
    rated = [tile.category for tile in known if tile.category is not None]
    category = worst(rated) if rated else None
    waiting = len(leaves) - len(known)
    return Tile(
        key=node.label,
        title=node.label,
        subtitle=node.kind.value,
        chip=f"{good}/{len(leaves)}" if not waiting else PENDING,
        category=category,
        marks=tuple(tile.category or StateCategory.UNKNOWN for tile in members),
        footer_left=footer,
        footer_right=(
            f"checking {waiting}" if waiting else (f"{good} up" if good else "none up")
        ),
        tooltip=node.tooltip or node.label,
    )


class NodeTilesPanel(Panel):
    def __init__(
        self,
        context: AppContext,
        tokens: Tokens,
        target: Target,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(context, tokens, target, parent)
        scope_name, *path = target.path
        self.scope = Scope[scope_name]
        self.path = tuple(path)
        self.loader = ScopeLoader(context, self.scope)
        self._children: dict[str, TreeNode] = {}
        self._branches: list[Branch] = []
        self._described: dict[int, Tile] = {}
        self._count_only = False
        self._generation = 0
        self._states: asyncio.Task[None] | None = None

        self.summary = QLabel(self)
        self.refresh_button = QPushButton("Refresh", self)
        self.refresh_button.clicked.connect(self.refresh)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addWidget(self.summary)
        controls.addStretch(1)
        controls.addWidget(self.refresh_button)

        self.grid = TileGrid(tokens, self)
        self.grid.activated.connect(self.open_member)
        self.grid.menuRequested.connect(self._menu)

        layout = self.base_layout()
        layout.addLayout(controls)
        layout.addWidget(self.grid, 1)
        if self.path:
            context_line = " ▸ ".join((self.scope.value, *self.path[:-1]))
        else:
            context_line = context.tango_host
        self.header.set_header(self.title, context_line)
        self.header.chip.setVisible(False)
        self._reload(max_age=STATE_MAX_AGE)

    @property
    def title(self) -> str:
        if self.path:
            return self.path[-1]
        return "Device Overview" if self.scope is Scope.DEVICES else self.scope.value

    def refresh(self) -> None:
        """Asks every leaf again: a refresh the user asks for is never cached."""
        self._reload(max_age=0.0)

    def _reload(self, *, max_age: float) -> None:
        self._generation += 1
        generation = self._generation
        if self._states is not None:
            self._states.cancel()
            self._states = None
        self.banner.clear()
        self.runner.run(
            self._walk_branches(),
            on_result=lambda branches: self._show_structure(generation, branches, max_age),
            on_error=self._failed,
        )

    # ------------------------------------------------------------ the first pass

    async def _walk_branches(self) -> list[Branch]:
        node = await self._find()
        children = list(await self.loader.children(node) if node else await self.loader.roots())
        branches = [Branch(child) for child in children]
        frontier = [branch for branch in branches if is_group(branch.node)]
        while frontier:
            loaded = await gather_limited(
                frontier, lambda branch: self.loader.children(branch.node)
            )
            next_frontier: list[Branch] = []
            for branch, nodes in zip(frontier, loaded, strict=True):
                branch.children = [Branch(child) for child in nodes]
                next_frontier += [child for child in branch.children if is_group(child.node)]
            frontier = next_frontier
        return branches

    async def _find(self) -> TreeNode | None:
        """Find the branch again from the scope's roots, by the labels on the way."""
        nodes = list(await self.loader.roots())
        node: TreeNode | None = None
        for label in self.path:
            node = next((item for item in nodes if item.label == label), None)
            if node is None:
                raise ObjectNotFound(
                    f"{label} is no longer in the {self.scope.value.lower()} tree"
                )
            nodes = list(await self.loader.children(node))
        return node

    def _show_structure(self, generation: int, branches: list[Branch], max_age: float) -> None:
        if generation != self._generation:
            return
        self._branches = branches
        self._children = {branch.node.label: branch.node for branch in branches}
        self._described = {}
        leaves = [leaf for branch in branches for leaf in branch.leaves()]
        self._count_only = len(leaves) > MEMBER_LIMIT
        for leaf in leaves:
            if isinstance(leaf.payload, HostSnapshot):
                self._described[id(leaf)] = host_tile(leaf.payload)
            elif leaf.kind not in LEAF_WORDS:
                self._described[id(leaf)] = plain_tile(leaf)
            elif self._count_only:
                self._described[id(leaf)] = pending_tile(leaf, chip="")
        self.grid.set_tiles(self._tiles())
        self._update_summary()
        if self._count_only:
            return
        waiting = [leaf for leaf in leaves if id(leaf) not in self._described]
        if waiting:
            self._states = self.runner.run(
                self._describe_all(generation, waiting, max_age), on_error=self._failed
            )

    # ----------------------------------------------------------- the second pass

    async def _describe_all(
        self, generation: int, leaves: Sequence[TreeNode], max_age: float
    ) -> None:
        """One chunk after another, so the calls in flight stay bounded."""
        for start in range(0, len(leaves), CHUNK):
            described = await self._describe(leaves[start : start + CHUNK], max_age)
            self._show_states(generation, described)

    async def _describe(
        self, leaves: Sequence[TreeNode], max_age: float
    ) -> list[tuple[TreeNode, Tile]]:
        devices = [leaf for leaf in leaves if isinstance(leaf.payload, DeviceName)]
        servers = [leaf for leaf in leaves if isinstance(leaf.payload, ServerName)]
        described: list[tuple[TreeNode, Tile]] = []
        if devices:
            snapshots = await self.context.inventory.recent_device_snapshots(
                [leaf.payload for leaf in devices], max_age=max_age
            )
            described += [
                (leaf, device_tile(snapshot, leaf.label))
                for leaf, snapshot in zip(devices, snapshots, strict=True)
            ]
        if servers:
            details = await Diagnostics(self.context.backend).server_details(
                [leaf.payload for leaf in servers]
            )
            described += [
                (leaf, server_tile(detail, leaf))
                for leaf, detail in zip(servers, details, strict=True)
            ]
        return described

    def _show_states(self, generation: int, described: list[tuple[TreeNode, Tile]]) -> None:
        if generation != self._generation:
            return
        for leaf, tile in described:
            self._described[id(leaf)] = tile
        for tile in self._tiles():
            self.grid.update_tile(tile)
        self._update_summary()

    # ------------------------------------------------------------------- display

    def _tile(self, branch: Branch) -> Tile:
        node = branch.node
        if not is_group(node):
            return self._described.get(id(node)) or pending_tile(node)
        members = [self._tile(child) for child in branch.children]
        leaf_nodes = list(branch.leaves())
        leaves = [self._described.get(id(leaf)) or pending_tile(leaf) for leaf in leaf_nodes]
        member_kinds = {child.node.kind for child in branch.children}
        member_word: str | None = None
        if any(is_group(child.node) for child in branch.children):
            member_word = next(iter(member_kinds)).value if len(member_kinds) == 1 else "member"
        return group_tile(
            node,
            members,
            leaves,
            member_word=member_word,
            word=leaf_word(leaf_nodes),
            count_only=self._count_only,
        )

    def _tiles(self) -> list[Tile]:
        return [self._tile(branch) for branch in self._branches]

    def _update_summary(self) -> None:
        children = list(self._children.values())
        kinds = sorted({child.kind.value for child in children})
        parts = [
            counted(sum(1 for child in children if child.kind.value == kind), kind)
            for kind in kinds
        ]
        leaf_nodes = [leaf for branch in self._branches for leaf in branch.leaves()]
        if any(is_group(child) for child in children):
            parts.append(counted(len(leaf_nodes), leaf_word(leaf_nodes)))
        if self._count_only:
            parts.append("too many to check, open a branch for states")
        else:
            tiles = [self._described.get(id(leaf)) for leaf in leaf_nodes]
            chips = Counter(tile.chip for tile in tiles if tile is not None and tile.chip)
            parts += [f"{amount} {chip}" for chip, amount in chips.most_common()]
            waiting = sum(1 for tile in tiles if tile is None)
            if waiting:
                parts.append(f"checking {waiting}…")
        self.summary.setText("   ·   ".join(parts) or "nothing")

    # -------------------------------------------------------------------- opening

    def open_member(self, key: str) -> None:
        """A branch opens as tiles of its own; a leaf opens its panel."""
        node = self._children.get(key)
        if node is None:
            return
        target = self.tiles_target(node) if node.expandable else target_of(node)
        if target is not None:
            self.context.open_target(target)

    def tiles_target(self, node: TreeNode) -> Target:
        return Target.tiles(self.scope.name, (*self.path, node.label))

    def member_items(self, key: str) -> MenuItems:
        node = self._children.get(key)
        if node is None:
            return []
        items: list[MenuEntry | None] = []
        target = target_of(node)
        if target is not None:
            items.append(
                MenuEntry("Open panel", lambda: self.context.open_target(target))
            )
        if node.expandable:
            items.append(
                MenuEntry(
                    "Open tiles",
                    lambda: self.context.open_target(self.tiles_target(node)),
                )
            )
        if items:
            items.append(SEPARATOR)
        items.append(MenuEntry("Refresh", self.refresh))
        return items

    def _menu(self, key: str, point: QPoint) -> None:
        card = self.grid.card(key)
        if card is not None:
            popup(card, point, self.member_items(key))

    def _failed(self, report: ErrorReport) -> None:
        self.banner.show_error(report, self.title)
