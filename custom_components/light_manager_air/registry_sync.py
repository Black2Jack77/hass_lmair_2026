"""Expected registry entries and confirmed configuration cleanup."""
from __future__ import annotations

import logging
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import device_registry as dr
from .const import DOMAIN, CONF_COVER_TIMINGS
from .coordinator import LightManagerAirCoordinator


_LOGGER = logging.getLogger(__package__)

def _expected_entity_registry_keys(
    hass: HomeAssistant, coordinator: LightManagerAirCoordinator
) -> set[tuple[str, str]]:
    """Return unique registry keys from the shared entity description map."""
    return set(_expected_entity_labels(hass, coordinator))


def _expected_entity_labels(
    hass: HomeAssistant,
    coordinator: LightManagerAirCoordinator,
) -> dict[tuple[str, str], str]:
    """Map expected (entity domain, unique ID) keys to readable labels.

    The domain is part of the key so a changed actuator type is detected.
    This is also the single source of truth for registry cleanup.
    """
    from .base_entity import LightManagerAirBaseEntity
    from .button import _BASIC_NAMES
    from .const import CONF_COVER_TIMINGS, CONF_ENTITY_ID, CONF_EXTERNAL_ENTITY, CONF_IGNORED_SCENE_ZONE
    from .cover import LightManagerAirCover
    from .entity_utils import command_name, is_single_action_actuator
    from .light import LightManagerAirLight
    from .switch import LightManagerAirSwitch

    device_id = coordinator.device_id
    labels: dict[tuple[str, str], str] = {
        ("remote", f"{device_id}_remote"): "Remote",
        ("sensor", f"{device_id}_last_radio_signal"): "Last Radio Signal",
        ("event", f"{device_id}_radio_event"): "Radio Signal",
        ("button", f"{device_id}_learn_radio_signal"): "Learn Radio Signal",
        ("button", f"{device_id}_show_radio_automation_yaml"): "Show Radio Automation YAML",
        ("button", f"{device_id}_synchronize"): "Synchronisieren",
        ("button", f"{device_id}_export_xml"): "Export XML",
        ("sensor", f"{device_id}_ip_address"): "IP Address",
        ("sensor", f"{device_id}_connection_status"): "Connection Status",
        ("sensor", f"{device_id}_zone_count"): "Zone Count",
        ("sensor", f"{device_id}_actuator_count"): "Actuator Count",
        ("sensor", f"{device_id}_scene_count"): "Scene Count",
        ("sensor", f"{device_id}_marker_count"): "Marker Count",
    }

    for marker in coordinator.markers:
        labels[("switch", f"{device_id}_marker_{marker.marker_id}")] = f"Marker {marker.marker_id}"

    for channel in coordinator.weather_channels:
        if channel.weather_id:
            labels[("weather", f"{device_id}_weather_{channel.channel_id}")] = f"Weather {channel.channel_id}"
        else:
            if channel.temperature != "":
                labels[("sensor", f"{device_id}_temperature_{channel.channel_id}")] = f"Temperature {channel.channel_id}"
            if channel.humidity is not None and channel.humidity > 0:
                labels[("sensor", f"{device_id}_humidity_{channel.channel_id}")] = f"Humidity {channel.channel_id}"

    for zone in coordinator.zones:
        if LightManagerAirBaseEntity.is_zone_ignored(zone.name, hass):
            continue
        for actuator in zone.actuators:
            label = f"{zone.name} → {actuator.name}"
            if LightManagerAirCover.check_actuator(actuator, zone.name, hass):
                labels[("cover", f"{device_id}_{zone.name}_{actuator.name}")] = label
                continue
            if LightManagerAirLight.check_actuator(actuator, zone.name, hass):
                labels[("light", f"{device_id}_{zone.name}_{actuator.type}_{actuator.name}")] = label
                continue
            if LightManagerAirSwitch.check_actuator(actuator, zone.name, hass):
                labels[("switch", f"{device_id}_{zone.name}_{actuator.name}")] = label
                continue
            if is_single_action_actuator(actuator):
                labels[("button", f"{device_id}_action_button_{zone.name}_{actuator.name}")] = label
                continue
            for index, command in enumerate(actuator.commands):
                name = command_name(command)
                if name in _BASIC_NAMES or name.endswith("%"):
                    continue
                labels[("button", f"{device_id}_button_{zone.name}_{actuator.name}_{index}_{command.name}")] = f"{label} → {name}"

    if not LightManagerAirBaseEntity.is_zone_ignored(CONF_IGNORED_SCENE_ZONE, hass):
        for index, scene in enumerate(coordinator.scenes):
            labels[("scene", f"{device_id}_scene_{scene.name}")] = scene.name
            labels[("button", f"{device_id}_scene_button_{index}_{scene.name}")] = scene.name

    for cover_cfg in hass.data.get(DOMAIN, {}).get(CONF_COVER_TIMINGS, []) or []:
        if cover_cfg.get(CONF_EXTERNAL_ENTITY, False):
            entity_id = cover_cfg[CONF_ENTITY_ID]
            labels[("cover", f"{DOMAIN}_cover_{entity_id.replace('.', '_')}")] = entity_id

    return labels


def _entity_registry_keys_for_entry(hass: HomeAssistant, entry: ConfigEntry) -> set[tuple[str, str]]:
    """Return current entity registry keys for this Light Manager Air entry."""
    registry = er.async_get(hass)
    return {
        (entity_entry.domain, entity_entry.unique_id)
        for entity_entry in registry.entities.values()
        if entity_entry.config_entry_id == entry.entry_id
        and entity_entry.platform == DOMAIN
        and entity_entry.unique_id
    }


def _entity_label_from_key(key: tuple[str, str]) -> str:
    """Return a readable label for an entity registry key.

    New entities are detected before Home Assistant has created their registry
    entries. At that point we only have the integration unique_id. Convert the
    known Light Manager Air unique_id patterns back into user-facing labels
    instead of showing raw internal IDs in the sync notification.
    """
    domain, unique_id = key

    def _pretty(value: str) -> str:
        """Format an XML/unique-id name for display."""
        return str(value).replace("_", " ").strip().title()

    if "_action_button_" in unique_id:
        raw = unique_id.split("_action_button_", 1)[1]
        zone, _, actuator = raw.partition("_")
        if actuator:
            return f"{_pretty(zone)} → {_pretty(actuator)}"
        return _pretty(raw)

    if "_button_" in unique_id:
        raw = unique_id.split("_button_", 1)[1]
        parts = [part for part in raw.split("_") if part]
        if len(parts) >= 4:
            zone = parts[0]
            actuator = parts[1]
            # parts[2] is the command index
            command = "_".join(parts[3:])
            return f"{_pretty(zone)} → {_pretty(actuator)} → {_pretty(command)}"
        if len(parts) >= 2:
            return f"{_pretty(parts[0])} → {_pretty('_'.join(parts[1:]))}"
        return _pretty(raw)

    if "_scene_button_" in unique_id:
        raw = unique_id.split("_scene_button_", 1)[1]
        _, _, scene = raw.partition("_")
        return _pretty(scene or raw)

    if "_scene_" in unique_id:
        return _pretty(unique_id.split("_scene_", 1)[1])

    if "_marker_" in unique_id:
        return f"Marker {unique_id.split('_marker_', 1)[1]}"

    # Main integration helper entities
    helper_labels = {
        "_remote": "Remote",
        "_last_radio_signal": "Last Radio Signal",
        "_radio_event": "Radio Signal",
        "_learn_radio_signal": "Learn Radio Signal",
        "_show_radio_automation_yaml": "Show Radio Automation YAML",
        "_synchronize": "Synchronisieren",
        "_export_xml": "Export XML",
        "_ip_address": "IP Address",
        "_connection_status": "Connection Status",
        "_zone_count": "Zone Count",
        "_actuator_count": "Actuator Count",
        "_scene_count": "Scene Count",
        "_marker_count": "Marker Count",
    }
    for suffix, label in helper_labels.items():
        if unique_id.endswith(suffix):
            return label

    return _pretty(unique_id) or f"{domain}: {unique_id}"


async def _async_cleanup_removed_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: LightManagerAirCoordinator,
) -> list[str]:
    """Remove entity registry entries that no longer exist in the Light Manager XML.

    Home Assistant keeps old registry entries after an integration reload. Without
    this cleanup, deleted or renamed AirStudio zones/actuators remain visible as
    stale entities. The cleanup is intentionally limited to entities belonging to
    this config entry and this integration domain.
    """
    expected = _expected_entity_registry_keys(hass, coordinator)
    registry = er.async_get(hass)
    removed: list[str] = []

    dynamic_prefixes = {
        "switch": (f"{coordinator.device_id}_marker_",),
        "sensor": (f"{coordinator.device_id}_temperature_", f"{coordinator.device_id}_humidity_"),
        "weather": (f"{coordinator.device_id}_weather_",),
    }

    for entity_entry in list(registry.entities.values()):
        if entity_entry.config_entry_id != entry.entry_id:
            continue
        if entity_entry.platform != DOMAIN:
            continue
        if not entity_entry.unique_id:
            continue
        # Compare both HA entity domain (light/switch/cover/button/...) and unique ID.
        # This removes stale entities when an AirStudio actuator changes type but
        # keeps the same zone/actuator based unique ID.
        if (entity_entry.domain, entity_entry.unique_id) in expected:
            continue
        # A missing live sample does not prove that the configured sensor was removed.
        if any(entity_entry.unique_id.startswith(prefix)
               and entity_entry.unique_id[len(prefix):].isdigit()
               for prefix in dynamic_prefixes.get(entity_entry.domain, ())):
            continue
        device_name = None
        if entity_entry.device_id:
            device = dr.async_get(hass).async_get(entity_entry.device_id)
            if device is not None:
                device_name = device.name
        entity_name = entity_entry.name or entity_entry.original_name
        if device_name and entity_name:
            label = f"{device_name} → {entity_name}"
        else:
            label = entity_name or _entity_label_from_key(
                (entity_entry.domain, entity_entry.unique_id)
            )
        registry.async_remove(entity_entry.entity_id)
        removed.append(label)

    if removed:
        _LOGGER.info(
            "Removed %s stale Light Manager Air entities after XML sync: %s",
            len(removed),
            ", ".join(removed),
        )
    return removed


def _expected_zone_device_labels(hass: HomeAssistant, coordinator: LightManagerAirCoordinator) -> dict[str, set[tuple[str, str]]]:
    """Return expected zone device labels and their supported identifiers."""
    from .base_entity import LightManagerAirBaseEntity

    labels: dict[str, set[tuple[str, str]]] = {}
    for zone in coordinator.zones:
        if LightManagerAirBaseEntity.is_zone_ignored(zone.name, hass):
            continue
        labels[zone.name] = {
            (DOMAIN, f"{coordinator.light_manager.mac_address}_{zone.name}"),
            (DOMAIN, f"{coordinator.device_id}_{zone.name}"),
        }
    return labels


def _added_device_labels_for_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: LightManagerAirCoordinator,
) -> list[str]:
    """Return expected zone devices that are not currently registered."""
    device_registry = dr.async_get(hass)
    existing_identifiers: set[tuple[str, str]] = set()
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        existing_identifiers.update(
            identifier for identifier in device.identifiers if identifier[0] == DOMAIN
        )

    added: list[str] = []
    for label, identifiers in _expected_zone_device_labels(hass, coordinator).items():
        if not (identifiers & existing_identifiers):
            added.append(label)
    return sorted(added, key=str.casefold)


def _expected_device_identifiers(hass: HomeAssistant, coordinator: LightManagerAirCoordinator) -> set[tuple[str, str]]:
    """Build the set of device identifiers that should exist for the current XML/config."""
    expected: set[tuple[str, str]] = {
        (DOMAIN, coordinator.light_manager.mac_address),
        (DOMAIN, f"{coordinator.light_manager.mac_address}_markers"),
    }

    # Keep both the MAC-based and device-ID-based zone identifiers.
    for identifiers in _expected_zone_device_labels(hass, coordinator).values():
        expected.update(identifiers)

    return expected


async def _async_cleanup_removed_devices(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: LightManagerAirCoordinator,
) -> list[str]:
    """Remove empty device registry entries that no longer exist in the XML.

    Entity cleanup alone is not enough: Home Assistant may keep an empty device
    around after all of its entities were removed. This removes only devices that
    belong to this config entry, have Light Manager Air identifiers, have no
    remaining entities and are not part of the current expected device list.
    """
    expected_identifiers = _expected_device_identifiers(hass, coordinator)
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    removed: list[str] = []

    for device in list(dr.async_entries_for_config_entry(device_registry, entry.entry_id)):

        lmair_identifiers = {
            identifier for identifier in device.identifiers if identifier[0] == DOMAIN
        }
        if not lmair_identifiers:
            continue

        if lmair_identifiers & expected_identifiers:
            continue

        if set(device.config_entries) != {entry.entry_id}:
            continue

        has_entities = any(
            entity_entry.device_id == device.id
            for entity_entry in entity_registry.entities.values()
        )
        if has_entities:
            continue

        device_registry.async_remove_device(device.id)
        removed.append(device.name or next(iter(lmair_identifiers))[1])

    if removed:
        _LOGGER.info(
            "Removed %s stale Light Manager Air devices after XML sync: %s",
            len(removed),
            ", ".join(removed),
        )
    return removed

async def _async_cleanup_if_confirmed(hass, entry, coordinator):
    """Only clean the registry after a second matching configuration read."""
    try:
        confirmed = await hass.async_add_executor_job(
            coordinator.light_manager.configuration_matches_fresh_snapshot
        )
    except ConnectionError as err:
        _LOGGER.warning("Light Manager Air cleanup skipped: configuration check failed: %s", err)
        confirmed = False
    if not confirmed:
        _LOGGER.warning("Light Manager Air cleanup skipped: configuration could not be confirmed")
        return [], [], True
    entities = await _async_cleanup_removed_entities(hass, entry, coordinator)
    devices = await _async_cleanup_removed_devices(hass, entry, coordinator)
    return entities, devices, False
