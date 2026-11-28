"""Small shared widgets: state chips, section headings, error banners."""

import html
from collections.abc import Callable, Sequence
from typing import TypeAlias

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QContextMenuEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from milonga.core.enums import StateCategory, TangoType
from milonga.core.errors import ErrorReport
from milonga.core.model import AttributeSpec, CommandSpec
from milonga.ui.format import parse_command_argument, parse_write_value
from milonga.ui.theme import Tokens, chip_name, mono_font, set_role


class StateChip(QLabel):
    """A state name on its own coloured ground."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("stateChip")
        self.setFont(mono_font())
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # A chip is read whole or not at all: the text beside it gives way.
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.category = StateCategory.UNKNOWN
        self.set_state("UNKNOWN", StateCategory.UNKNOWN)

    def set_state(self, text: str, category: StateCategory) -> None:
        self.setText(text)
        self.category = category
        set_role(self, "chip", chip_name(category))


class ElidedLabel(QLabel):
    """One line that ends in "…" when it has no room, instead of being cut.

    It asks for no width of its own, so whatever sits beside it keeps its
    size; the whole text is in the tooltip whenever it is shortened."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._tooltip = ""

    def setToolTip(self, text: str) -> None:
        self._tooltip = text
        super().setToolTip(text)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def displayed(self) -> str:
        """The text as it fits now."""
        width = self.contentsRect().width()
        return self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, width)

    def paintEvent(self, event: QPaintEvent) -> None:
        shown = self.displayed()
        if shown != self.text() and not self._tooltip:
            super().setToolTip(self.text())
        elif shown == self.text() and not self._tooltip:
            super().setToolTip("")
        painter = QPainter(self)
        style = self.style()
        style.drawItemText(
            painter,
            self.contentsRect(),
            int(self.alignment()),
            self.palette(),
            self.isEnabled(),
            shown,
            self.foregroundRole(),
        )
        painter.end()


LinkPart: TypeAlias = tuple[str, Callable[[], None] | None]
"""A piece of text, and what clicking it does; ``None`` leaves it plain."""


class LinkLabel(QLabel):
    """Text whose parts can be clicked, such as ``class · server · host``.

    Links take the accent colour of the current theme, and follow it when the
    theme changes."""

    def __init__(
        self, tokens: Tokens, separator: str = " · ", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._separator = separator
        self._parts: list[LinkPart] = []
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.linkActivated.connect(self._follow)

    def set_parts(self, parts: Sequence[LinkPart]) -> None:
        self._parts = list(parts)
        self._render()

    def set_plain(self, text: str) -> None:
        self.set_parts([(text, None)] if text else [])

    def plain(self) -> str:
        """The text as read, without the markup."""
        return self._separator.join(text for text, _ in self._parts)

    def links(self) -> list[str]:
        """The parts that can be clicked."""
        return [text for text, action in self._parts if action is not None]

    def follow(self, text: str) -> None:
        """Click the part reading ``text``."""
        for part, action in self._parts:
            if part == text and action is not None:
                action()
                return
        raise KeyError(text)

    def _follow(self, href: str) -> None:
        _text, action = self._parts[int(href)]
        if action is not None:
            action()

    def _render(self) -> None:
        colour = self._tokens.accent
        pieces = [
            html.escape(text)
            if action is None
            else f'<a href="{index}" style="color: {colour}; text-decoration: none;">'
            f"{html.escape(text)}</a>"
            for index, (text, action) in enumerate(self._parts)
        ]
        self.setText(html.escape(self._separator).join(pieces))

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._render()


class SectionLabel(QLabel):
    def __init__(self, text: str, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(text.upper(), parent)
        set_role(self, "role", "section")


class ErrorBanner(QFrame):
    """Errors appear in the panel that caused them, not in a modal dialog."""

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("errorBanner")
        self.setVisible(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._summary = QLabel(self)
        self._summary.setWordWrap(True)
        self._detail = QLabel(self)
        self._detail.setWordWrap(True)
        self._detail.setFont(mono_font())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(2)
        layout.addWidget(self._summary)
        layout.addWidget(self._detail)

    def show_error(self, report: ErrorReport, context: str = "") -> None:
        self._summary.setText(f"{context}: {report.message}" if context else report.message)
        self._detail.setText(
            "\n".join(f"{frame.reason}  {frame.description}" for frame in report.frames)
        )
        self._detail.setVisible(bool(report.frames))
        self.setVisible(True)

    def clear(self) -> None:
        self.setVisible(False)


class HeaderBar(QWidget):
    """Panel title: a monospace object name, a chip, and dimmed context.

    The context can link to what the object belongs to; a right click asks
    the panel what it offers."""

    menuRequested = Signal(QPoint)

    def __init__(self, tokens: Tokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self.name = QLabel(self)
        font = mono_font()
        font.setPointSize(13)
        font.setBold(True)
        self.name.setFont(font)
        self.chip = StateChip(tokens, self)
        self.context = LinkLabel(tokens, parent=self)
        set_role(self.context, "role", "muted")
        self.context.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.path = LinkLabel(tokens, " ▸ ", self)
        set_role(self.path, "role", "muted")
        self.path.setVisible(False)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(self.path)
        layout.addWidget(self.name)
        layout.addWidget(self.chip)
        layout.addWidget(self.context, 1)

    def set_header(self, name: str, context: str = "") -> None:
        self.name.setText(name)
        self.context.set_plain(context)

    def set_context(self, parts: Sequence[LinkPart], separator: str = " · ") -> None:
        self.context._separator = separator
        self.context.set_parts(parts)

    def set_path(self, parts: Sequence[LinkPart]) -> None:
        """The levels above the object, read before its name:
        ``Device Overview ▸ sys ▸`` **database**."""
        self.path.set_parts([*parts, ("", None)] if parts else [])
        self.path.setVisible(bool(parts))

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self.menuRequested.emit(event.pos())


class WriteBar(QWidget):
    """Writing a value is always an explicit action, never a side effect."""

    writeRequested = Signal(str, object)

    def __init__(
        self, tokens: Tokens, *, read_only: bool = False, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._read_only = read_only
        self._spec: AttributeSpec | None = None

        self.caption = QLabel("Set point", self)
        set_role(self.caption, "role", "muted")
        self.name = QLabel("—", self)
        self.name.setFont(mono_font())
        self.editor = QLineEdit(self)
        self.editor.setFont(mono_font())
        self.editor.returnPressed.connect(self._submit)
        self.button = QPushButton("Write", self)
        self.button.clicked.connect(self._submit)
        self.message = QLabel(self)
        set_role(self.message, "role", "error")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.caption)
        layout.addWidget(self.name)
        layout.addWidget(self.editor, 1)
        layout.addWidget(self.button)
        layout.addWidget(self.message, 1)
        self.set_target(None)

    def set_target(self, spec: AttributeSpec | None, value: str = "") -> None:
        self._spec = spec
        writable = spec is not None and spec.writable.writable and not self._read_only
        self.name.setText(spec.name if spec else "—")
        self.editor.setEnabled(writable)
        self.button.setEnabled(writable)
        self.editor.setText(value if writable else "")
        self.message.clear()
        if spec is None:
            self.editor.setPlaceholderText("select an attribute")
        elif self._read_only:
            self.editor.setPlaceholderText("session is read-only")
        elif not spec.writable.writable:
            self.editor.setPlaceholderText(f"{spec.name} is read-only")
        else:
            self.editor.setPlaceholderText(f"{spec.data_type.value}")

    def show_message(self, text: str, *, error: bool = True) -> None:
        set_role(self.message, "role", "error" if error else "success")
        self.message.setText(text)

    def _submit(self) -> None:
        if self._spec is None or not self.editor.isEnabled():
            return
        try:
            value = parse_write_value(self.editor.text(), self._spec)
        except ValueError as error:
            self.show_message(str(error))
            return
        self.message.clear()
        self.writeRequested.emit(self._spec.name, value)


class CommandBar(QWidget):
    """Runs one command with a typed argument and shows what came back."""

    executeRequested = Signal(str, object)

    def __init__(
        self, tokens: Tokens, *, read_only: bool = False, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._read_only = read_only
        self._spec: CommandSpec | None = None

        self.caption = QLabel("Command", self)
        set_role(self.caption, "role", "muted")
        self.name = QLabel("—", self)
        self.name.setFont(mono_font())
        self.editor = QLineEdit(self)
        self.editor.setFont(mono_font())
        self.editor.returnPressed.connect(self._submit)
        self.button = QPushButton("Execute", self)
        self.button.clicked.connect(self._submit)
        self.result = QLabel(self)
        self.result.setFont(mono_font())
        self.result.setWordWrap(True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.caption)
        layout.addWidget(self.name)
        layout.addWidget(self.editor, 1)
        layout.addWidget(self.button)
        layout.addWidget(self.result, 2)
        self.set_target(None)

    def set_target(self, spec: CommandSpec | None) -> None:
        self._spec = spec
        runnable = spec is not None and not self._read_only
        takes_argument = spec is not None and spec.in_type is not TangoType.VOID
        self.name.setText(spec.name if spec else "—")
        self.button.setEnabled(runnable)
        self.editor.setEnabled(runnable and takes_argument)
        self.editor.clear()
        self.result.clear()
        if spec is None:
            self.editor.setPlaceholderText("select a command")
        elif self._read_only:
            self.editor.setPlaceholderText("session is read-only")
        elif takes_argument:
            self.editor.setPlaceholderText(spec.in_description or spec.in_type.value)
        else:
            self.editor.setPlaceholderText("takes no argument")

    def show_result(self, text: str, *, error: bool = False) -> None:
        set_role(self.result, "role", "error" if error else "")
        self.result.setText(text)

    def _submit(self) -> None:
        if self._spec is None or not self.button.isEnabled():
            return
        argin: object = None
        if self._spec.in_type is not TangoType.VOID:
            try:
                argin = parse_command_argument(self.editor.text(), self._spec.in_type)
            except ValueError as error:
                self.show_result(str(error), error=True)
                return
        self.result.clear()
        self.executeRequested.emit(self._spec.name, argin)
