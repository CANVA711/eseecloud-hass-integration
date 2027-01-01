"""Camera platform for EseeCloud: one still camera per recorder channel.

Each camera shows the picture attached to the most recent cloud alarm of its
channel.  Pictures come from the vendor cloud, where the recorder has already
uploaded them, so viewing them uses none of the recorder's own data plan.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_DEVICE_NAME,
    CONF_ESEEID,
    DATA_CLIENT,
    DATA_COORDINATOR,
    DATA_DEVICE,
    DOMAIN,
)
from .coordinator import EseeAlarmCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: EseeAlarmCoordinator = data[DATA_COORDINATOR]
    client = data[DATA_CLIENT]
    device = data.get(DATA_DEVICE)

    if device is not None:
        # No identifier or secret here, only the kind of connection it uses.
        _LOGGER.warning(
            "recorder type: system=%r tutk_id=%s channels=%s",
            device.system, "yes" if device.tutkid else "no",
            device.channel_count,
        )

    # Drop the live / last-clip cameras created by earlier versions.
    registry = er.async_get(hass)
    for item in er.async_entries_for_config_entry(registry, entry.entry_id):
        if item.domain == "camera" and "_picture_ch" not in item.unique_id:
            registry.async_remove(item.entity_id)

    known: set[int] = set()

    @callback
    def _add_new_channels() -> None:
        new = set(coordinator.last_by_channel) - known
        if new:
            known.update(new)
            async_add_entities(
                EseeChannelCamera(coordinator, client, entry, ch)
                for ch in sorted(new)
            )

    _add_new_channels()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_channels))


class EseeChannelCamera(CoordinatorEntity[EseeAlarmCoordinator], Camera):
    """Picture of the latest alarm on one recorder channel."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EseeAlarmCoordinator,
        client,
        entry: ConfigEntry,
        channel: int,
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        Camera.__init__(self)
        self._client = client
        self._channel = channel
        self._eseeid = entry.data[CONF_ESEEID]
        self._device_name = entry.data.get(CONF_DEVICE_NAME, self._eseeid)
        self._attr_unique_id = f"{self._eseeid}_picture_ch{channel}"
        self._attr_name = f"Caméra {channel + 1:02d}"
        self._image: bytes | None = None
        self._image_key: str | None = None
        self._lock = asyncio.Lock()

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._eseeid)},
            name=self._device_name,
            manufacturer="EseeCloud",
            model="Cloud camera",
        )

    @property
    def extra_state_attributes(self) -> dict | None:
        ev = self.coordinator.last_by_channel.get(self._channel)
        if ev is None:
            return None
        attrs = {"channel": ev.channel, "event_type": ev.event_type}
        stamp = ev.dev_time or ev.time
        if stamp:
            attrs["last_picture"] = datetime.fromtimestamp(
                stamp, timezone.utc
            ).isoformat()
        return attrs

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        async with self._lock:
            ev = self.coordinator.last_by_channel.get(self._channel)
            data = self.coordinator.data
            if ev is None or not data or ev.unique_key == self._image_key:
                return self._image
            try:
                self._image = await self.hass.async_add_executor_job(
                    self._client.event_snapshot, ev, data.read_token
                )
                self._image_key = ev.unique_key
            except Exception as err:  # noqa: BLE001
                # Never log err itself: it may contain a signed URL.
                _LOGGER.warning(
                    "picture of channel %d unavailable (%s)",
                    self._channel + 1, type(err).__name__,
                )
            return self._image
