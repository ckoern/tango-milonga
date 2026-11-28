"""Database browsing, shaped for lazy trees."""

import time
from collections.abc import Callable, Sequence

from milonga.core.backend.protocol import TangoBackend
from milonga.core.enums import DeviceAvailability
from milonga.core.errors import DeviceUnreachable, ErrorReport, TangoError
from milonga.core.model import (
    DeviceInfo,
    DeviceSnapshot,
    DeviceStateInfo,
    ServerInfo,
    ServerSnapshot,
)
from milonga.core.names import DeviceName, ServerName
from milonga.core.tasks import gather_limited

STATE_MAX_AGE = 10.0
"""Seconds a device state stays good enough for an overview. Opening a
branch as tiles right after the overview showed it asks nobody again."""


class Inventory:
    def __init__(
        self, backend: TangoBackend, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._backend = backend
        self._clock = clock
        self._recent: dict[DeviceName, tuple[float, DeviceSnapshot]] = {}

    async def domains(self, pattern: str = "*") -> tuple[str, ...]:
        return await self._backend.get_device_domain_list(pattern)

    async def families(self, domain: str) -> tuple[str, ...]:
        return await self._backend.get_device_family_list(domain)

    async def members(self, domain: str, family: str) -> tuple[str, ...]:
        return await self._backend.get_device_member_list(domain, family)

    async def device_snapshot(
        self, device: DeviceName, *, with_state: bool = True
    ) -> DeviceSnapshot:
        try:
            info = await self._backend.get_device_info(device)
        except TangoError as error:
            return DeviceSnapshot(
                DeviceInfo(device, "", ServerName("unknown", "unknown")),
                error=ErrorReport.from_exception(error),
                availability=DeviceAvailability.NOT_EXPORTED,
            )
        if not info.exported:
            return DeviceSnapshot(info, availability=DeviceAvailability.NOT_EXPORTED)
        if not with_state:
            return DeviceSnapshot(info)
        try:
            state = await self._backend.get_device_state(device)
        except DeviceUnreachable as error:
            snapshot = DeviceSnapshot(
                info,
                error=ErrorReport.from_exception(error),
                availability=DeviceAvailability.NOT_RUNNING,
            )
        except TangoError as error:
            snapshot = DeviceSnapshot(
                info,
                error=ErrorReport.from_exception(error),
                availability=DeviceAvailability.NO_ANSWER,
            )
        else:
            snapshot = DeviceSnapshot(info, state, availability=DeviceAvailability.RUNNING)
        self._recent[device] = (self._clock(), snapshot)
        return snapshot

    async def device_snapshots(
        self, devices: Sequence[DeviceName], *, with_state: bool = True
    ) -> tuple[DeviceSnapshot, ...]:
        async def load(device: DeviceName) -> DeviceSnapshot:
            return await self.device_snapshot(device, with_state=with_state)

        return await gather_limited(devices, load)

    async def recent_device_snapshots(
        self, devices: Sequence[DeviceName], *, max_age: float = STATE_MAX_AGE
    ) -> tuple[DeviceSnapshot, ...]:
        """Snapshots with state, reusing any taken less than ``max_age`` ago.

        Only devices the database lists as exported are asked for their state;
        ``max_age=0`` asks every one of those again. One that refuses the
        connection is not running, whatever the database says.
        """
        now = self._clock()
        stale = [
            device
            for device in dict.fromkeys(devices)
            if device not in self._recent or now - self._recent[device][0] >= max_age
        ]
        fetched = dict(zip(stale, await self.device_snapshots(stale), strict=True))
        return tuple(
            fetched[device] if device in fetched else self._recent[device][1]
            for device in devices
        )

    async def server_snapshot(self, server: ServerName) -> ServerSnapshot:
        try:
            info = await self._backend.get_server_info(server)
        except TangoError:
            info = ServerInfo(server)
        devices = await self._backend.get_device_list_for_server(server)
        classes = await self._backend.get_server_class_list(server)
        return ServerSnapshot(info, classes=classes, device_count=len(devices))

    async def devices_of_class(self, class_name: str) -> tuple[DeviceName, ...]:
        return await self._backend.get_device_list_for_class(class_name)

    async def devices_of_server(self, server: ServerName) -> tuple[DeviceName, ...]:
        return await self._backend.get_device_list_for_server(server)

    async def resolve(self, text: str) -> DeviceName | None:
        """Accept a device name or an alias."""
        try:
            device = DeviceName.parse(text)
        except ValueError:
            try:
                return await self._backend.get_device_from_alias(text)
            except TangoError:
                return None
        return device if device in await self._backend.get_device_list() else None

    @staticmethod
    def unknown_state() -> DeviceStateInfo:
        return DeviceStateInfo()
