"""The Light Manager Air integration."""
from __future__ import annotations

import logging
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from .const import (
    DOMAIN,
    MAPPING_SCHEMA,
    CONF_MAPPINGS,
    CONF_ENTITY_CONVERSIONS,
    CONVERSION_SCHEMA,
    CONF_IGNORED_ZONES,
    CONF_COVER_TIMINGS,
    COVER_TIMING_SCHEMA,
    SERVICE_RELOAD_FIXTURES,
    SERVICE_SEND_COMMAND,
    SERVICE_SEND_RAW_COMMAND,
    SERVICE_START_RADIO_LEARNING,
    SERVICE_SHOW_RADIO_AUTOMATION_YAML,
    SERVICE_EXPORT_XML,
)
from .coordinator import LightManagerAirCoordinator

from .diagnostic_helpers import (
    _parse_radio_code, _automation_yaml_for_radio_code,
    _create_radio_automation_notification, _count_actuators,
    _format_sync_list, _sync_summary_message, _write_xml_debug_files,
)
from .registry_sync import (
    _expected_entity_registry_keys, _expected_entity_labels,
    _entity_registry_keys_for_entry, _entity_label_from_key,
    _async_cleanup_removed_entities, _expected_zone_device_labels,
    _added_device_labels_for_entry, _expected_device_identifiers,
    _async_cleanup_removed_devices, _async_cleanup_if_confirmed,
)
from .service_handlers import (
    register_services, RELOAD_FIXTURES_SERVICE_SCHEMA, SEND_COMMAND_SERVICE_SCHEMA,
    SEND_RAW_COMMAND_SERVICE_SCHEMA, START_RADIO_LEARNING_SERVICE_SCHEMA,
    SHOW_RADIO_AUTOMATION_YAML_SERVICE_SCHEMA, EXPORT_XML_SERVICE_SCHEMA,
)

_LOGGER = logging.getLogger(__package__)

PLATFORMS = [
    Platform.LIGHT,
    Platform.SCENE,
    Platform.COVER,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.REMOTE,
    Platform.WEATHER,
    Platform.SENSOR,
    Platform.EVENT,
]

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema({
            vol.Optional(CONF_MAPPINGS): vol.All(
                cv.ensure_list, [MAPPING_SCHEMA]
            ),
            vol.Optional(CONF_ENTITY_CONVERSIONS): vol.All(
                cv.ensure_list, [CONVERSION_SCHEMA]
            ),
            vol.Optional(CONF_IGNORED_ZONES, default=[]): vol.All(cv.ensure_list, [cv.string]),
            vol.Optional(CONF_COVER_TIMINGS): vol.All(
                cv.ensure_list, [COVER_TIMING_SCHEMA]
            ),
        })
    },
    extra=vol.ALLOW_EXTRA,
)

async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Light Manager Air component."""
    if DOMAIN not in config:
        return True

    hass.data.setdefault(DOMAIN, {})

    if CONF_MAPPINGS in config[DOMAIN]:
        hass.data[DOMAIN][CONF_MAPPINGS] = config[DOMAIN][CONF_MAPPINGS]
    if CONF_ENTITY_CONVERSIONS in config[DOMAIN]:
        hass.data[DOMAIN][CONF_ENTITY_CONVERSIONS] = config[DOMAIN][CONF_ENTITY_CONVERSIONS]
    if CONF_IGNORED_ZONES in config[DOMAIN]:
        hass.data[DOMAIN][CONF_IGNORED_ZONES] = config[DOMAIN][CONF_IGNORED_ZONES]
    if CONF_COVER_TIMINGS in config[DOMAIN]:
        hass.data[DOMAIN][CONF_COVER_TIMINGS] = config[DOMAIN][CONF_COVER_TIMINGS]

    return True

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Light Manager Air from a config entry."""

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault("entries", set()).add(entry.entry_id)

    lm_coordinator = LightManagerAirCoordinator(hass, entry)
    await lm_coordinator.async_setup()
    await lm_coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = lm_coordinator

    existing_entity_keys = _entity_registry_keys_for_entry(hass, entry)
    expected_entity_labels = _expected_entity_labels(hass, lm_coordinator)
    expected_entity_keys = set(expected_entity_labels)
    added_entities = sorted(
        (
            expected_entity_labels.get(key, _entity_label_from_key(key))
            for key in expected_entity_keys - existing_entity_keys
        ),
        key=str.casefold,
    )
    added_devices = _added_device_labels_for_entry(hass, entry, lm_coordinator)

    removed_entities, removed_devices, cleanup_skipped = await _async_cleanup_if_confirmed(
        hass, entry, lm_coordinator
    )
    sync_stats = {
        "cleanup_skipped": cleanup_skipped,
        "added_entities": len(added_entities),
        "added_entities_list": added_entities,
        "added_devices": len(added_devices),
        "added_devices_list": added_devices,
        "removed_entities": len(removed_entities),
        "removed_entities_list": removed_entities,
        "removed_devices": len(removed_devices),
        "removed_devices_list": removed_devices,
    }
    hass.data[DOMAIN].setdefault("last_sync_stats", {})[entry.entry_id] = sync_stats

    if any(sync_stats[key] for key in ("added_entities", "added_devices", "removed_entities", "removed_devices")):
        _LOGGER.info(
            "Light Manager Air sync changes: added_devices=%s; added_entities=%s; removed_devices=%s; removed_entities=%s",
            ", ".join(added_devices) or "none",
            ", ".join(added_entities) or "none",
            ", ".join(removed_devices) or "none",
            ", ".join(removed_entities) or "none",
        )

    register_services(hass, entry)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    lm_coordinator._start_enabled_update_handler(initial=True)

    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await hass.data[DOMAIN][entry.entry_id].async_stop()
        hass.data[DOMAIN].pop(entry.entry_id)
        entries = hass.data[DOMAIN].get("entries", set())
        entries.discard(entry.entry_id)

        if not entries:
            for service in (SERVICE_RELOAD_FIXTURES, SERVICE_SEND_COMMAND, SERVICE_SEND_RAW_COMMAND, SERVICE_START_RADIO_LEARNING, SERVICE_SHOW_RADIO_AUTOMATION_YAML, SERVICE_EXPORT_XML):
                if hass.services.has_service(DOMAIN, service):
                    hass.services.async_remove(DOMAIN, service)

    return unload_ok
