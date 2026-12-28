"""Read-only Hik-Connect device and call status sensors."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfInformation
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN

CALL_STATES = ["idle", "ringing", "call in progress", "unknown"]


def _last_offline(status: dict[str, Any]) -> datetime | None:
    timestamp = status.get("offline_timestamp")
    if not isinstance(timestamp, (int, float)) or timestamp <= 0:
        return None
    return datetime.fromtimestamp(timestamp / 1000, tz=UTC)


def _online_state(status: dict[str, Any]) -> str:
    online = status.get("online")
    return "unknown" if online is None else ("online" if online else "offline")


def _storage_present(status: dict[str, Any]) -> str:
    present = status.get("storage_present")
    return "unknown" if present is None else ("present" if present else "not present")


def _upgrade_state(status: dict[str, Any]) -> str:
    available = status.get("upgrade_available")
    return "unknown" if available is None else ("available" if available else "none")


# key, name, icon, unit, device class, state class, enum options, value function
_DEVICE_SENSORS: tuple[
    tuple[
        str,
        str,
        str | None,
        str | None,
        SensorDeviceClass | None,
        SensorStateClass | None,
        list[str] | None,
        Callable[[dict[str, Any]], Any],
    ],
    ...,
] = (
    ("connectivity", "Connectivity", "mdi:lan-connect", None,
     SensorDeviceClass.ENUM, None,
     ["online", "offline", "unknown"], _online_state),
    ("model", "Model", "mdi:devices", None, None, None, None,
     lambda status: status.get("model")),
    ("firmware", "Firmware", "mdi:chip", None, None, None, None,
     lambda status: status.get("firmware")),
    ("wifi_signal", "Wi-Fi signal", "mdi:wifi", "%", None,
     SensorStateClass.MEASUREMENT, None, lambda status: status.get("wifi_signal")),
    ("connection_type", "Connection type", "mdi:lan", None,
     SensorDeviceClass.ENUM, None, ["wired", "wireless"],
     lambda status: status.get("connection_type")),
    ("local_ip", "LAN IP", "mdi:ip-network-outline", None, None, None, None,
     lambda status: status.get("local_ip")),
    ("wan_ip", "WAN IP", "mdi:ip-network", None, None, None, None,
     lambda status: status.get("wan_ip")),
    ("last_offline", "Last offline", "mdi:clock-alert-outline", None,
     SensorDeviceClass.TIMESTAMP, None, None, _last_offline),
    ("firmware_update", "Firmware update", "mdi:package-up", None,
     SensorDeviceClass.ENUM, None, ["available", "none", "unknown"], _upgrade_state),
    ("storage_present", "Storage", "mdi:sd", None,
     SensorDeviceClass.ENUM, None, ["present", "not present", "unknown"], _storage_present),
    ("storage_capacity", "Storage capacity", "mdi:sd", UnitOfInformation.GIGABYTES,
     SensorDeviceClass.DATA_SIZE, SensorStateClass.MEASUREMENT, None,
     lambda status: status.get("storage_capacity_gb")),
    ("storage_health", "Storage health", "mdi:harddisk", None,
     SensorDeviceClass.ENUM, None, ["healthy", "problem", "unknown"],
     lambda status: status.get("storage_health")),
    ("device_time", "Device local time", "mdi:clock-outline", None, None, None,
     None, lambda status: (status.get("device_time") or {}).get("localTime")),
    ("device_timezone", "Device time zone", "mdi:earth", None, None, None,
     None, lambda status: (status.get("device_time") or {}).get("timeZone")),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime = hass.data[DOMAIN][entry.entry_id]
    serial = str(entry.data["device_serial"])
    device_info = {
        "identifiers": {(DOMAIN, serial)},
        "manufacturer": "Hikvision",
        "name": entry.data.get("device_name") or f"Hikvision {serial}",
        "model": entry.data.get("device_model"),
    }
    entities: list[SensorEntity] = [
        HikCallStatusSensor(runtime["call_coordinator"], serial, device_info)
    ]
    entities.extend(
        HikDeviceStatusSensor(runtime["device_coordinator"], serial, device_info, *spec)
        for spec in _DEVICE_SENSORS
    )
    async_add_entities(entities)


class HikCallStatusSensor(CoordinatorEntity, SensorEntity):
    """Call state reported by the Hik-Connect cloud API."""

    _attr_has_entity_name = True
    _attr_name = "Call status"
    _attr_icon = "mdi:phone"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CALL_STATES

    def __init__(self, coordinator, serial: str, device_info: dict[str, Any]) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._device_info = device_info
        self._attr_unique_id = f"{DOMAIN}_{serial}_call_status"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(**self._device_info)

    @property
    def native_value(self) -> str:
        status = (self.coordinator.data or {}).get("status", "unknown")
        return status if status in CALL_STATES else "unknown"


class HikDeviceStatusSensor(CoordinatorEntity, SensorEntity):
    """A read-only entity backed by the slow device telemetry coordinator."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator,
        serial: str,
        device_info: dict[str, Any],
        key: str,
        name: str,
        icon: str | None,
        unit: str | None,
        device_class: SensorDeviceClass | None,
        state_class: SensorStateClass | None,
        options: list[str] | None,
        value_fn: Callable[[dict[str, Any]], Any],
    ) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._device_info = device_info
        self._key = key
        self._value_fn = value_fn
        self._attr_name = name
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        self._attr_options = options
        self._attr_unique_id = f"{DOMAIN}_{serial}_{key}"

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(**self._device_info)

    @property
    def native_value(self):
        return self._value_fn(self.coordinator.data or {})
