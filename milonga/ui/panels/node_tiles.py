"""The children of one branch of a tree, as tiles.

Double-clicking a branch asks what is in it and how each member is: the
families of a domain, the instances of a server, the devices of a class. With
no branch given, the tiles start at the scope's roots — the Device Overview is
the device tree seen that way. A tile that holds others expands in place, as
deep as the tree goes.

Loading happens in two passes. The first walks the database down to the
leaves (devices, servers, hosts) and shows every tile at once, with its
counts and a pending chip. The second asks the leaves how they are, a few at
a time, and each answer shows as soon as it arrives — so a device whose host
is down, and takes seconds to fail, holds up nothing but its own tile.
"""

import asyncio
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QToolButton,
    QWidget,
)

from milonga.core.enums import DeviceAvailability, StateCategory
from milonga.core.errors import ErrorReport, ObjectNotFound, TangoError
from milonga.core.model import DeviceSnapshot, HostSnapshot
from milonga.core.names import DeviceName, ServerName
from milonga.core.services.diagnostics import Diagnostics, ServerDetail, format_uptime
from milonga.core.services.inventory import STATE_MAX_AGE
from milonga.core.tasks import gather_limited
from milonga.ui.context import AppContext, Target
from milonga.ui.format import NO_ANSWER, device_explanation, device_note, device_status
from milonga.ui.menus import SEPARATOR, MenuEntry, MenuItems, fill_menu, popup
from milonga.ui.models.tree import NodeKind, TreeNode
from milonga.ui.navigator import Scope, ScopeLoader, target_of
from milonga.ui.panels.base import Panel
from milonga.ui.panels.overview import host_tile
from milonga.ui.theme import Tokens
from milonga.ui.tiles import Tile, TileNode, TilePath, TileTree
from milonga.ui.widgets import ElidedLabel, LinkPart


def counted(amount: int, word: str) -> str:
    """``1 family`` / ``3 families``, for the node kinds shown on the tiles."""
    if amount == 1:
        return f"{amount} {word}"
    plural = f"{word[:-1]}ies" if word.endswith("y") else f"{word}s"
    return f"{amount} {plural}"


MEMBER_LIMIT = 5000
"""Above this many leaves, a view is counted rather than looked at: asking
every device of a whole site how it is would be a flood of calls. Expanding a
branch then asks the leaves under it, if they are no more than this."""

IN_FLIGHT = 8
"""Leaves asked at the same time, for the whole panel."""

RENDER_INTERVAL_MS = 100
"""Answers arriving closer together than this are drawn together: a view of
thousands of devices redraws a few times a second, not once per device."""

PENDING = "…"

CARD_LIMIT = 1000
"""Expanding a level everywhere stops short of more cards than this: past it,
the view is no longer something to look at."""

PROBLEMS = frozenset(
    {
        StateCategory.FAULT,
        StateCategory.WARNING,
        StateCategory.UNKNOWN,
        StateCategory.INACTIVE,
    }
)
"""What "problems only" keeps. A moving motor is busy, not a problem; a device
that is not running is, as is one that does not answer."""


def is_problem(tile: Tile) -> bool:
    return tile.category in PROBLEMS


def is_settled_fine(tile: Tile) -> bool:
    """Known, and nothing wrong under it: what "problems only" hides.

    Tiles still waiting for states, and branches nobody checked, stay."""
    return (
        tile.chip != PENDING
        and tile.category is not None
        and tile.category not in PROBLEMS
    )

LEAF_WORDS: dict[NodeKind, str] = {
    NodeKind.DEVICE: "device",
    NodeKind.HOST: "host",
}
"""Kinds that are described by asking them, not by what they contain."""

ASKED_GROUPS = frozenset({NodeKind.SERVER})
"""Branches that are also asked about themselves: a server is described by its
devices, and by whether its process runs."""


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
    """The chip is the device's own state, or that it does not run; how the
    database sees it goes under it — never a PID of a process that is gone."""
    chip, category = device_status(snapshot)
    explanation = device_explanation(snapshot)
    no_answer = snapshot.availability is DeviceAvailability.NO_ANSWER
    return Tile(
        key=label,
        title=label,
        subtitle=snapshot.info.class_name or "—",
        chip=chip,
        category=category,
        footer_left=str(snapshot.info.server),
        footer_right=device_note(snapshot),
        small_footer=True,
        tooltip=f"{snapshot.name}\n{explanation}" if explanation else str(snapshot.name),
        alert=no_answer or (snapshot.error is not None and not snapshot.info.exported),
    )


def server_note(detail: ServerDetail) -> tuple[str, str, bool]:
    """Whether a server's process runs, for the corner of its tile: the short
    text, a sentence for the tooltip, and whether it needs attention."""
    if detail.stale:
        return (
            "stale export",
            "Not running: its admin device is still exported, but nothing answers; "
            "it stopped without unexporting.",
            False,
        )
    if detail.error is not None:
        return NO_ANSWER.lower(), f"Running, but it does not answer: {detail.error.message}", True
    if detail.running:
        since = detail.started_at.strftime("%Y-%m-%d %H:%M") if detail.started_at else "?"
        return (
            f"pid {detail.pid}" if detail.pid else "running",
            f"Running since {since}, up {format_uptime(detail.uptime())}.",
            False,
        )
    return "stopped", "Not running.", False


def server_group_tile(tile: Tile, node: TreeNode, detail: ServerDetail | None, asked: bool) -> Tile:
    """A server as a branch of its devices, with its own run state in the corner.

    The chip and colour stay those of its devices, as for any branch, so a
    running server with a faulty device is a problem like any other."""
    subtitle = node.detail or node.kind.value
    if detail is None:
        return replace(tile, subtitle=subtitle, footer_right=PENDING if asked else "")
    note, explanation, alert = server_note(detail)
    return replace(
        tile,
        subtitle=subtitle,
        footer_right=note,
        tooltip=f"{detail.name}\n{explanation}",
        alert=alert or tile.alert,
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

    def asked(self) -> Iterator[TreeNode]:
        """Everything under it that is asked how it is: the leaves, and the
        branches that answer for themselves too."""
        if self.node.kind in ASKED_GROUPS and is_group(self.node):
            yield self.node
        if not is_group(self.node):
            yield self.node
            return
        for child in self.children:
            yield from child.asked()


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
        self._branches: list[Branch] = []
        self._described: dict[int, Tile] = {}
        self._servers: dict[int, ServerDetail] = {}
        self._requested: set[int] = set()
        self._expanded: set[TilePath] = set()
        self._count_only = False
        self._generation = 0
        self._max_age = STATE_MAX_AGE
        self._states: list[asyncio.Task[None]] = []
        self._slots = asyncio.Semaphore(IN_FLIGHT)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(RENDER_INTERVAL_MS)
        self._render_timer.timeout.connect(self._render)
        self._memo: dict[int, Tile] = {}
        self._problems_only = False

        self.summary = ElidedLabel(self)
        self.refresh_button = QPushButton("Refresh", self)
        self.refresh_button.clicked.connect(self.refresh)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        self.problems_box = QCheckBox("Problems only", self)
        self.problems_box.setToolTip("Hide what is known to be fine, at every depth")
        self.problems_box.toggled.connect(self.set_problems_only)
        self.expand_button = QToolButton(self)
        self.expand_button.setText("Expand")
        self.expand_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.expand_menu = QMenu(self.expand_button)
        self.expand_menu.aboutToShow.connect(
            lambda: fill_menu(self.expand_menu, self.expand_items())
        )
        self.expand_button.setMenu(self.expand_menu)

        controls.addWidget(self.summary, 1)
        controls.addWidget(self.problems_box)
        controls.addWidget(self.expand_button)
        controls.addWidget(self.refresh_button)

        self.grid = TileTree(tokens, self)
        self.grid.activated.connect(self.activate)
        self.grid.toggled.connect(self.toggle)
        self.grid.menuRequested.connect(self._menu)

        layout = self.base_layout()
        layout.addLayout(controls)
        layout.addWidget(self.grid, 1)
        self.header.set_header(self.title, "" if self.path else context.tango_host)
        if self.path:
            self.header.set_path(self.breadcrumb())
        self.header.chip.setVisible(False)
        self._reload(max_age=STATE_MAX_AGE)

    @property
    def title(self) -> str:
        if self.path:
            return self.path[-1]
        return self.root_title

    @property
    def root_title(self) -> str:
        return "Device Overview" if self.scope is Scope.DEVICES else self.scope.value

    def breadcrumb(self) -> list[LinkPart]:
        """The way down to this branch; each step opens that level as tiles."""
        steps = [(self.root_title, Target.tiles(self.scope.name, ()))]
        steps += [
            (label, Target.tiles(self.scope.name, self.path[: depth + 1]))
            for depth, label in enumerate(self.path[:-1])
        ]
        return [(label, self.open(target)) for label, target in steps]

    @property
    def expanded(self) -> frozenset[TilePath]:
        return frozenset(self._expanded)

    def refresh(self) -> None:
        """Asks every leaf again: a refresh the user asks for is never cached.

        What is expanded stays expanded, as long as it is still there."""
        self._reload(max_age=0.0)

    def _reload(self, *, max_age: float) -> None:
        self._generation += 1
        generation = self._generation
        self._max_age = max_age
        for task in self._states:
            task.cancel()
        self._states = []
        self.banner.clear()
        self.runner.run(
            self._walk_branches(),
            on_result=lambda branches: self._show_structure(generation, branches),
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

    def _show_structure(self, generation: int, branches: list[Branch]) -> None:
        if generation != self._generation:
            return
        self._branches = branches
        self._described = {}
        self._servers = {}
        self._requested = set()
        leaves = [leaf for branch in branches for leaf in branch.leaves()]
        self._count_only = len(leaves) > MEMBER_LIMIT
        for leaf in leaves:
            if isinstance(leaf.payload, HostSnapshot):
                self._described[id(leaf)] = host_tile(leaf.payload)
            elif leaf.kind not in LEAF_WORDS:
                self._described[id(leaf)] = plain_tile(leaf)
        if self._count_only:
            asked = [
                node
                for path in sorted(self._expanded, key=len)
                if (branch := self.branch(path)) is not None
                for node in branch.asked()
            ]
        else:
            asked = [node for branch in branches for node in branch.asked()]
        if not self._request(generation, asked):
            self._render()

    # ----------------------------------------------------------- the second pass

    def _request(self, generation: int, leaves: Sequence[TreeNode]) -> bool:
        """Ask the leaves not asked yet; says whether there were any, in which
        case the view has been redrawn with them pending."""
        waiting = [
            leaf
            for leaf in dict.fromkeys(leaves)
            if id(leaf) not in self._described
            and id(leaf) not in self._servers
            and id(leaf) not in self._requested
        ]
        if not waiting:
            return False
        self._requested.update(id(leaf) for leaf in waiting)
        self._render()
        task = self.runner.run(
            self._describe_all(generation, waiting, self._max_age), on_error=self._failed
        )
        if task is not None:
            self._states.append(task)
            task.add_done_callback(
                lambda done: self._states.remove(done) if done in self._states else None
            )
        return True

    async def _describe_all(
        self, generation: int, leaves: Sequence[TreeNode], max_age: float
    ) -> None:
        """Every leaf on its own, a few at a time; each shows when it answers.

        The last answer is drawn at once, so a finished load never waits for
        the timer."""

        async def one(leaf: TreeNode) -> None:
            async with self._slots:
                try:
                    answer = await self._describe(leaf, max_age)
                except TangoError as error:
                    self._failed(ErrorReport.from_exception(error))
                    return
            if answer is not None:
                self._show_state(generation, leaf, answer)

        await asyncio.gather(*(one(leaf) for leaf in leaves))
        if generation == self._generation:
            self._render_timer.stop()
            self._render()

    async def _describe(self, leaf: TreeNode, max_age: float) -> Tile | ServerDetail | None:
        if isinstance(leaf.payload, DeviceName):
            (snapshot,) = await self.context.inventory.recent_device_snapshots(
                [leaf.payload], max_age=max_age
            )
            return device_tile(snapshot, leaf.label)
        if isinstance(leaf.payload, ServerName):
            return await Diagnostics(self.context.backend).server_detail(leaf.payload)
        return None

    def _show_state(
        self, generation: int, leaf: TreeNode, answer: Tile | ServerDetail
    ) -> None:
        """Record an answer; draw it with the others arriving about now."""
        if generation != self._generation:
            return
        if isinstance(answer, ServerDetail):
            self._servers[id(leaf)] = answer
        else:
            self._described[id(leaf)] = answer
        if not self._render_timer.isActive():
            self._render_timer.start()

    # ------------------------------------------------------------------ expanding

    def branch(self, path: TilePath) -> Branch | None:
        """The branch at ``path``, keys counted from this panel's own level."""
        branches = self._branches
        found: Branch | None = None
        for key in path:
            found = next((branch for branch in branches if branch.node.label == key), None)
            if found is None:
                return None
            branches = found.children
        return found

    def can_expand(self, path: TilePath) -> bool:
        branch = self.branch(path)
        return branch is not None and is_group(branch.node) and bool(branch.children)

    def toggle(self, path: TilePath) -> None:
        """Expand a branch in place, or fold it back into its tile.

        Folding keeps what was open inside it, so opening it again shows the
        same depth as before."""
        if path in self._expanded:
            self._expanded.discard(path)
            self._render()
            return
        branch = self.branch(path)
        if branch is None or not self.can_expand(path):
            return
        self._expanded.add(path)
        self._render()
        if self._count_only and sum(1 for _ in branch.leaves()) <= MEMBER_LIMIT:
            self._request(self._generation, list(branch.asked()))

    # ------------------------------------------------------------------- display

    def _leaf_tile(self, node: TreeNode) -> Tile:
        described = self._described.get(id(node))
        if described is not None:
            return described
        return pending_tile(node, PENDING if id(node) in self._requested else "")

    def _tile(self, branch: Branch) -> Tile:
        """What a branch shows, worked out once per render."""
        tile = self._memo.get(id(branch.node))
        if tile is None:
            tile = self._memo[id(branch.node)] = self._work_out(branch)
        return tile

    def _work_out(self, branch: Branch) -> Tile:
        node = branch.node
        if not is_group(node):
            return self._leaf_tile(node)
        members = [self._tile(child) for child in branch.children]
        leaf_nodes = list(branch.leaves())
        leaves = [self._leaf_tile(leaf) for leaf in leaf_nodes]
        member_kinds = {child.node.kind for child in branch.children}
        member_word: str | None = None
        if any(is_group(child.node) for child in branch.children):
            member_word = next(iter(member_kinds)).value if len(member_kinds) == 1 else "member"
        unchecked = not any(
            id(leaf) in self._requested or id(leaf) in self._described for leaf in leaf_nodes
        )
        tile = group_tile(
            node,
            members,
            leaves,
            member_word=member_word,
            word=leaf_word(leaf_nodes),
            count_only=unchecked,
        )
        if node.kind in ASKED_GROUPS:
            return server_group_tile(
                tile, node, self._servers.get(id(node)), id(node) in self._requested
            )
        return tile

    def _shown(self, branch: Branch) -> bool:
        return not (self._problems_only and is_settled_fine(self._tile(branch)))

    def _view(self, branch: Branch, path: TilePath) -> TileNode:
        expandable = self.can_expand(path)
        tile = replace(self._tile(branch), expandable=expandable)
        if not (expandable and path in self._expanded):
            return TileNode(tile)
        return TileNode(tile, expanded=True, children=self._views(branch.children, path))

    def _views(self, branches: Sequence[Branch], path: TilePath = ()) -> tuple[TileNode, ...]:
        return tuple(
            self._view(branch, (*path, branch.node.label))
            for branch in branches
            if self._shown(branch)
        )

    def _render(self) -> None:
        self._memo.clear()
        self.grid.set_nodes(self._views(self._branches))
        self._update_summary()

    # ----------------------------------------------------- expanding many at once

    def set_problems_only(self, on: bool) -> None:
        """Hide every tile known to be fine, at every depth."""
        if self.problems_box.isChecked() != on:
            self.problems_box.setChecked(on)
            return
        self._problems_only = on
        self._render()

    @property
    def problems_only(self) -> bool:
        return self._problems_only

    def _walk_shown(
        self, branches: Sequence[Branch], path: TilePath = ()
    ) -> Iterator[tuple[TilePath, Branch]]:
        """Every branch on screen: shown, under nothing folded."""
        for branch in branches:
            if not self._shown(branch):
                continue
            here = (*path, branch.node.label)
            yield here, branch
            if here in self._expanded:
                yield from self._walk_shown(branch.children, here)

    def next_level(self) -> list[TilePath]:
        """The shallowest branches on screen that are not open yet."""
        candidates = [
            path
            for path, _branch in self._walk_shown(self._branches)
            if path not in self._expanded and self.can_expand(path)
        ]
        if not candidates:
            return []
        depth = min(len(path) for path in candidates)
        return [path for path in candidates if len(path) == depth]

    def _cards_after(self, paths: Sequence[TilePath]) -> int:
        on_screen = sum(1 for _ in self._walk_shown(self._branches))
        added = 0
        for path in paths:
            branch = self.branch(path)
            if branch is not None:
                added += sum(1 for child in branch.children if self._shown(child))
        return on_screen + added

    def all_paths(self) -> list[TilePath]:
        """Every branch that can open, at every depth."""
        found: list[TilePath] = []

        def visit(branches: Sequence[Branch], path: TilePath) -> None:
            for branch in branches:
                if is_group(branch.node) and branch.children:
                    here = (*path, branch.node.label)
                    found.append(here)
                    visit(branch.children, here)

        visit(self._branches, ())
        return found

    def _cards_when_all_open(self) -> int:
        def count(branches: Sequence[Branch]) -> int:
            return sum(
                1 + count(branch.children) for branch in branches if self._shown(branch)
            )

        return count(self._branches)

    def expand_all(self) -> None:
        if self._cards_when_all_open() > CARD_LIMIT:
            return
        self._expanded.update(self.all_paths())
        self._render()

    def expand_level(self) -> None:
        paths = self.next_level()
        if not paths or self._cards_after(paths) > CARD_LIMIT:
            return
        for path in paths:
            self.toggle(path)

    def problem_paths(self) -> list[TilePath]:
        """Every branch on the way down to a problem, and nothing else."""
        self._memo.clear()
        found: list[TilePath] = []

        def visit(branches: Sequence[Branch], path: TilePath) -> None:
            for branch in branches:
                here = (*path, branch.node.label)
                if self.can_expand(here) and is_problem(self._tile(branch)):
                    found.append(here)
                    visit(branch.children, here)

        visit(self._branches, ())
        return found

    def expand_problems(self) -> None:
        self._expanded = set(self.problem_paths())
        self._render()

    def collapse_all(self) -> None:
        self._expanded.clear()
        self._render()

    def expand_items(self) -> MenuItems:
        self._memo.clear()
        level = self.next_level()
        too_many = bool(level) and self._cards_after(level) > CARD_LIMIT
        closed = [path for path in self.all_paths() if path not in self._expanded]
        all_too_many = bool(closed) and self._cards_when_all_open() > CARD_LIMIT
        return [
            MenuEntry(
                "Expand all (too many tiles)" if all_too_many else "Expand all",
                self.expand_all,
                bool(closed) and not all_too_many,
            ),
            MenuEntry(
                "Expand one more level (too many tiles)" if too_many else "Expand one more level",
                self.expand_level,
                bool(level) and not too_many,
            ),
            MenuEntry("Expand problems", self.expand_problems, bool(self.problem_paths())),
            SEPARATOR,
            MenuEntry("Collapse all", self.collapse_all, bool(self._expanded)),
        ]

    def _update_summary(self) -> None:
        children = [branch.node for branch in self._branches]
        kinds = sorted({child.kind.value for child in children})
        parts = [
            counted(sum(1 for child in children if child.kind.value == kind), kind)
            for kind in kinds
        ]
        leaf_nodes = [leaf for branch in self._branches for leaf in branch.leaves()]
        if any(is_group(child) for child in children):
            parts.append(counted(len(leaf_nodes), leaf_word(leaf_nodes)))
        tiles = [self._described.get(id(leaf)) for leaf in leaf_nodes]
        chips = Counter(tile.chip for tile in tiles if tile is not None and tile.chip)
        parts += [f"{amount} {chip}" for chip, amount in chips.most_common()]
        waiting = sum(
            1
            for leaf in leaf_nodes
            if id(leaf) in self._requested and id(leaf) not in self._described
        )
        if waiting:
            parts.append(f"checking {waiting}…")
        if self._count_only:
            parts.append("too many to check at once: expand a branch for its states")
        if self._problems_only:
            hidden = sum(1 for branch in self._branches if not self._shown(branch))
            if hidden == len(self._branches) and hidden:
                parts.append("no problems")
            elif hidden:
                parts.append(f"{hidden} fine, hidden")
        text = "   ·   ".join(parts) or "nothing"
        self.summary.setText(text)

    # -------------------------------------------------------------------- opening

    def activate(self, path: TilePath) -> None:
        """A branch opens as tiles of its own; a leaf opens its panel."""
        branch = self.branch(path)
        if branch is None:
            return
        node = branch.node
        target = self.tiles_target(path) if node.expandable else target_of(node)
        if target is not None:
            self.context.open_target(target)

    def open_member(self, key: str) -> None:
        self.activate((key,))

    def tiles_target(self, path: TilePath) -> Target:
        return Target.tiles(self.scope.name, (*self.path, *path))

    def items(self, path: TilePath) -> MenuItems:
        branch = self.branch(path)
        if branch is None:
            return []
        node = branch.node
        items: list[MenuEntry | None] = []
        if self.can_expand(path):
            label = "Collapse" if path in self._expanded else "Expand"
            items += [MenuEntry(label, lambda: self.toggle(path)), SEPARATOR]
        target = target_of(node)
        if target is not None:
            items.append(
                MenuEntry("Open panel", lambda: self.context.open_target(target))
            )
        if node.expandable:
            items.append(
                MenuEntry(
                    "Open tiles",
                    lambda: self.context.open_target(self.tiles_target(path)),
                )
            )
        if items and items[-1] is not None:
            items.append(SEPARATOR)
        items.append(MenuEntry("Refresh", self.refresh))
        return items

    def member_items(self, key: str) -> MenuItems:
        return self.items((key,))

    def _menu(self, path: TilePath, widget: QWidget | None, point: QPoint) -> None:
        if widget is not None:
            popup(widget, point, self.items(path))

    def _failed(self, report: ErrorReport) -> None:
        self.banner.show_error(report, self.title)
