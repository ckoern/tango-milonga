"""Server panel: registration, served classes and devices."""

from PySide6.QtWidgets import QTabWidget, QWidget

from milonga.core.enums import DeviceAvailability, StateCategory
from milonga.core.errors import ErrorReport
from milonga.core.model import DeviceSnapshot, ServerInfo
from milonga.core.names import ServerName
from milonga.core.services.inventory import STATE_MAX_AGE
from milonga.ui.context import AppContext, Target
from milonga.ui.menus import MenuEntry, MenuItems
from milonga.ui.models.tables import ObjectTableModel
from milonga.ui.panels.base import InfoForm, Panel
from milonga.ui.panels.columns import device_columns
from milonga.ui.theme import Tokens
from milonga.ui.widgets import LinkPart


class ServerPanel(Panel):
    def __init__(
        self,
        context: AppContext,
        tokens: Tokens,
        target: Target,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(context, tokens, target, parent)
        self._loaded = False
        self.server = ServerName.parse(target.name)
        self.info = InfoForm(tokens, self)
        self.devices = ObjectTableModel(device_columns(), self)
        self._host = ""

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self.info, "Info")
        self.tabs.addTab(
            self.make_table(self.devices, on_activate=self.open_device), "Devices"
        )

        layout = self.base_layout()
        layout.addWidget(self.tabs, 1)
        self.header.set_header(str(self.server))
        self.refresh()

    def refresh(self) -> None:
        self.banner.clear()
        backend = self.context.backend
        self.runner.run(
            backend.get_server_info(self.server), on_result=self._apply_info, on_error=self._failed
        )
        self.runner.run(
            self.context.inventory.device_snapshot(self.server.admin_device),
            on_result=self._apply_run_state,
        )
        self.runner.run(self._load_devices(), on_result=self._apply_devices, on_error=self._failed)
        self.runner.run(
            backend.get_server_class_list(self.server),
            on_result=lambda classes: self.info.set_links(
                [
                    (
                        "Classes",
                        [(name, self.open(Target.device_class(name))) for name in classes],
                    )
                ]
            ),
            on_error=self._failed,
        )

    def open_device(self, snapshot: DeviceSnapshot) -> None:
        self.context.open_target(Target.device(snapshot.name))

    def header_items(self) -> MenuItems:
        items: list[MenuEntry | None] = [
            MenuEntry("Show devices as tiles", self.open(Target.server_devices(self.server))),
        ]
        if self._host:
            items.append(MenuEntry("Open host panel", self.open(Target.host(self._host))))
        return items

    async def _load_devices(self) -> tuple[DeviceSnapshot, ...]:
        devices = await self.context.backend.get_device_list_for_server(self.server)
        # The first load may reuse states seconds old, from the view this panel
        # was opened from; a refresh the user asks for asks the devices again.
        max_age = 0.0 if self._loaded else STATE_MAX_AGE
        self._loaded = True
        return await self.context.inventory.recent_device_snapshots(devices, max_age=max_age)

    def _apply_info(self, info: ServerInfo) -> None:
        self._host = info.host
        host: LinkPart = (
            (info.host, self.open(Target.host(info.host))) if info.host else ("unassigned", None)
        )
        self.header.set_context([host, (f"level {info.level}", None)])
        self.info.set_links([("Host", [host] if info.host else [])])
        self.info.set_fields(
            [
                ("Startup level", str(info.level) if info.level else "not controlled"),
                ("Controlled", "yes" if info.controlled else "no"),
                ("Admin device", str(self.server.admin_device)),
            ]
        )

    def _apply_run_state(self, snapshot: DeviceSnapshot) -> None:
        """A server runs when its admin device answers. Exported is not enough:
        a server that crashed leaves its admin device exported."""
        pid = snapshot.info.pid
        match snapshot.availability:
            case DeviceAvailability.RUNNING:
                self.header.chip.set_state("RUNNING", StateCategory.NOMINAL)
                shown = str(pid or "—")
            case DeviceAvailability.NO_ANSWER:
                self.header.chip.set_state("NO ANSWER", StateCategory.UNKNOWN)
                shown = str(pid or "—")
            case DeviceAvailability.NOT_RUNNING:
                self.header.chip.set_state("STOPPED", StateCategory.FAULT)
                shown = f"— (was {pid}, stale export)" if pid else "— (stale export)"
            case _:
                self.header.chip.set_state("STOPPED", StateCategory.FAULT)
                shown = "—"
        self.info.set_fields([("PID", shown)])

    def _apply_devices(self, snapshots: tuple[DeviceSnapshot, ...]) -> None:
        self.devices.set_rows(snapshots)
        self.tabs.setTabText(1, f"Devices ({len(snapshots)})")

    def _failed(self, report: ErrorReport) -> None:
        self.banner.show_error(report, str(self.server))
