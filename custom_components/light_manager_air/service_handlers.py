"""Light Manager Air service definitions and registration."""
from __future__ import annotations

from datetime import datetime
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.components import persistent_notification
from .const import (
    ATTR_ENTRY_ID,
    DOMAIN,
    SERVICE_RELOAD_FIXTURES,
    SERVICE_SEND_COMMAND,
    SERVICE_SEND_RAW_COMMAND,
    SERVICE_START_RADIO_LEARNING,
    SERVICE_SHOW_RADIO_AUTOMATION_YAML,
    SERVICE_EXPORT_XML,
    ATTR_ZONE,
    ATTR_ACTUATOR,
    ATTR_COMMAND,
    ATTR_COMMAND_INDEX,
    ATTR_PAYLOAD,
    ATTR_TIMEOUT,
    ATTR_CODE,
)

from .diagnostic_helpers import _count_actuators, _write_xml_debug_files, _sync_summary_message
from .radio_learning import _build_radio_learning_handlers


RELOAD_FIXTURES_SERVICE_SCHEMA = vol.Schema({vol.Optional(ATTR_ENTRY_ID): cv.string})

SEND_COMMAND_SERVICE_SCHEMA = vol.Schema({
    vol.Optional(ATTR_ENTRY_ID): cv.string,
    vol.Required(ATTR_ZONE): cv.string,
    vol.Required(ATTR_ACTUATOR): cv.string,
    vol.Optional(ATTR_COMMAND): cv.string,
    vol.Optional(ATTR_COMMAND_INDEX): vol.Coerce(int),
})

SEND_RAW_COMMAND_SERVICE_SCHEMA = vol.Schema({
    vol.Optional(ATTR_ENTRY_ID): cv.string,
    vol.Required(ATTR_PAYLOAD): cv.string,
})

START_RADIO_LEARNING_SERVICE_SCHEMA = vol.Schema({
    vol.Optional(ATTR_ENTRY_ID): cv.string,
    vol.Optional(ATTR_TIMEOUT, default=30): vol.All(vol.Coerce(int), vol.Range(min=5, max=300)),
})

SHOW_RADIO_AUTOMATION_YAML_SERVICE_SCHEMA = vol.Schema({
    vol.Optional(ATTR_CODE): cv.string,
})

EXPORT_XML_SERVICE_SCHEMA = vol.Schema({vol.Optional(ATTR_ENTRY_ID): cv.string})


def register_services(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Register integration-wide services once, preserving the entry fallback."""
    def _get_service_coordinator(target_entry_id: str | None):
        target_entry_id = target_entry_id or entry.entry_id
        coordinator = hass.data[DOMAIN].get(target_entry_id)
        if coordinator is None:
            raise HomeAssistantError(f"Light Manager Air entry '{target_entry_id}' not found")
        return coordinator

    start_radio_learning, show_radio_automation_yaml = _build_radio_learning_handlers(
        hass, entry, _get_service_coordinator
    )

    async def _async_handle_send_command_service(call):
        coordinator = _get_service_coordinator(call.data.get(ATTR_ENTRY_ID))
        zone_name = call.data[ATTR_ZONE]
        actuator_name = call.data[ATTR_ACTUATOR]
        command_name = call.data.get(ATTR_COMMAND)
        command_index = call.data.get(ATTR_COMMAND_INDEX)

        for zone in coordinator.zones:
            if zone.name != zone_name:
                continue
            for actuator in zone.actuators:
                if actuator.name != actuator_name:
                    continue
                commands = actuator.commands
                selected = None
                if command_name is not None:
                    selected = next((cmd for cmd in commands if cmd.name and cmd.name.lower() == command_name.lower()), None)
                    if selected is None:
                        selected = next((cmd for cmd in commands if cmd.name and command_name.lower() in cmd.name.lower()), None)
                if selected is None and command_index is not None:
                    try:
                        selected = commands[command_index]
                    except IndexError as exc:
                        raise HomeAssistantError(f"Command index {command_index} not found for {zone_name}/{actuator_name}") from exc
                if selected is None and len(commands) == 1:
                    selected = commands[0]
                if selected is None:
                    raise HomeAssistantError(f"Command not found for {zone_name}/{actuator_name}")
                await hass.async_add_executor_job(selected.call)
                await coordinator.async_refresh_after_command()
                return
        raise HomeAssistantError(f"Actuator '{zone_name}/{actuator_name}' not found")

    async def _async_handle_send_raw_command_service(call):
        coordinator = _get_service_coordinator(call.data.get(ATTR_ENTRY_ID))
        payload = call.data[ATTR_PAYLOAD]
        await hass.async_add_executor_job(coordinator.light_manager.send_raw_command, payload)
        await coordinator.async_refresh_after_command()

    async def _async_handle_export_xml_service(call):
        coordinator = _get_service_coordinator(call.data.get(ATTR_ENTRY_ID))
        xml_text = await hass.async_add_executor_job(
            coordinator.light_manager.load_config_xml_text,
            True,
        )
        # Refresh parsed fixtures from the same XML source so the next diagnostics
        # and sync cycle use exactly what was exported.
        coordinator.zones, coordinator.scenes = await hass.async_add_executor_job(
            coordinator.light_manager.load_fixtures,
            False,
        )
        latest_path, snapshot_path, size_bytes = await hass.async_add_executor_job(
            _write_xml_debug_files,
            hass.config.path(),
            xml_text,
        )
        hass.data[DOMAIN].setdefault("xml_debug", {})[coordinator.entry.entry_id] = {
            "latest_path": latest_path,
            "snapshot_path": snapshot_path,
            "size_bytes": size_bytes,
            "zones": len(coordinator.zones),
            "actuators": _count_actuators(coordinator),
            "scenes": len(coordinator.scenes),
            "exported_at": datetime.now().isoformat(),
        }
        persistent_notification.async_create(
            hass,
            "\n".join([
                "Die aktuelle config.xml wurde vom Light Manager Air geladen und gespeichert.",
                "",
                f"**Letzte XML:** `{latest_path}`",
                f"**Snapshot:** `{snapshot_path}`",
                f"**Größe:** {size_bytes} Bytes",
                f"**Zonen:** {len(coordinator.zones)}",
                f"**Aktoren/Geräte:** {_count_actuators(coordinator)}",
                f"**Szenen:** {len(coordinator.scenes)}",
            ]),
            title="Light Manager Air XML exportiert",
            notification_id="light_manager_air_xml_export",
        )

    async def _async_handle_reload_service(call):
        target_entry_id = call.data.get(ATTR_ENTRY_ID, entry.entry_id)
        await hass.config_entries.async_reload(target_entry_id)
        coordinator = hass.data[DOMAIN].get(target_entry_id)
        if coordinator is not None:
            sync_stats = hass.data[DOMAIN].get("last_sync_stats", {}).get(target_entry_id, {})
            persistent_notification.async_create(
                hass,
                _sync_summary_message(coordinator, sync_stats),
                title="Light Manager Air synchronisiert",
                notification_id="light_manager_air_sync_complete",
            )

    for name, handler, schema in (
        (SERVICE_RELOAD_FIXTURES, _async_handle_reload_service, RELOAD_FIXTURES_SERVICE_SCHEMA),
        (SERVICE_SEND_COMMAND, _async_handle_send_command_service, SEND_COMMAND_SERVICE_SCHEMA),
        (SERVICE_SEND_RAW_COMMAND, _async_handle_send_raw_command_service, SEND_RAW_COMMAND_SERVICE_SCHEMA),
        (SERVICE_START_RADIO_LEARNING, start_radio_learning, START_RADIO_LEARNING_SERVICE_SCHEMA),
        (SERVICE_SHOW_RADIO_AUTOMATION_YAML, show_radio_automation_yaml, SHOW_RADIO_AUTOMATION_YAML_SERVICE_SCHEMA),
        (SERVICE_EXPORT_XML, _async_handle_export_xml_service, EXPORT_XML_SERVICE_SCHEMA),
    ):
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(DOMAIN, name, handler, schema=schema)
