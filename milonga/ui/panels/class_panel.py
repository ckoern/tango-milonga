"""Class panel: the defaults every device of a class inherits, and its instances."""

from PySide6.QtWidgets import QTabWidget, QWidget

from milonga.core.commands import PropertyTarget
from milonga.core.errors import ErrorReport
from milonga.core.model import DeviceSnapshot
from milonga.core.services.inventory import STATE_MAX_AGE
from milonga.ui.context import AppContext, Target
from milonga.ui.menus import MenuEntry, MenuItems
from milonga.ui.models.tables import ObjectTableModel
from milonga.ui.panels.base import Panel
from milonga.ui.panels.columns import device_columns
from milonga.ui.property_editor import PropertyEditor
from milonga.ui.theme import Tokens


class ClassPanel(Panel):
    def __init__(
        self,
        context: AppContext,
        tokens: Tokens,
        target: Target,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(context, tokens, target, parent)
        self._loaded = False
        self.class_name = target.name
        self.properties = PropertyEditor(
            context, tokens, PropertyTarget.device_class(target.name), self.runner, self
        )
        self.properties.failed.connect(self._failed)
        self.devices = ObjectTableModel(device_columns(), self)

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self.properties, "Class properties")
        self.tabs.addTab(
            self.make_table(
                self.devices,
                on_activate=lambda row: context.open_target(Target.device(row.name)),
            ),
            "Devices",
        )

        layout = self.base_layout()
        layout.addWidget(self.tabs, 1)
        self.header.set_header(self.class_name, "device class")
        self.header.chip.setVisible(False)
        self.refresh()

    def refresh(self) -> None:
        self.banner.clear()
        self.properties.refresh()
        self.runner.run(self._load_devices(), on_result=self._apply_devices, on_error=self._failed)

    async def _load_devices(self) -> tuple[DeviceSnapshot, ...]:
        devices = await self.context.inventory.devices_of_class(self.class_name)
        # The first load may reuse states seconds old, from the view this panel
        # was opened from; a refresh the user asks for asks the devices again.
        max_age = 0.0 if self._loaded else STATE_MAX_AGE
        self._loaded = True
        return await self.context.inventory.recent_device_snapshots(devices, max_age=max_age)

    def header_items(self) -> MenuItems:
        return [
            MenuEntry(
                "Show devices as tiles",
                self.open(Target.tiles("CLASSES", (self.class_name,))),
            )
        ]

    def _apply_devices(self, snapshots: tuple[DeviceSnapshot, ...]) -> None:
        self.devices.set_rows(snapshots)
        self.tabs.setTabText(1, f"Devices ({len(snapshots)})")

    def _failed(self, report: ErrorReport) -> None:
        self.banner.show_error(report, self.class_name)
