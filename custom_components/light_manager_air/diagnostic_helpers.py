"""Diagnostic notifications and XML export helpers."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from homeassistant.core import HomeAssistant
from homeassistant.components import persistent_notification
from .coordinator import LightManagerAirCoordinator


def _parse_radio_code(code: str | None) -> tuple[str | None, str | None]:
    """Split a Light Manager radio code into protocol and raw code parts."""
    if not isinstance(code, str) or not code:
        return None, None
    if "_" not in code:
        return None, code
    protocol, raw_code = code.split("_", 1)
    return protocol.upper(), raw_code


def _automation_yaml_for_radio_code(code: str) -> str:
    """Return a ready-to-copy automation YAML snippet for a radio code."""
    safe_alias = str(code).replace('"', '\"')
    return (
        f'alias: Radio Signal {safe_alias}\n'
        'description: "Triggered by a learned Light Manager Air radio signal"\n'
        'triggers:\n'
        '  - trigger: event\n'
        '    event_type: radio_signal\n'
        '    event_data:\n'
        f'      code: {safe_alias}\n'
        'conditions: []\n'
        'actions: []\n'
        'mode: single'
    )


def _create_radio_automation_notification(hass: HomeAssistant, code: str, protocol: str | None = None, raw_code: str | None = None) -> None:
    """Create a persistent notification with ready-to-copy automation YAML."""
    yaml = _automation_yaml_for_radio_code(code)
    details = [
        f"**Code:** `{code}`",
    ]
    if protocol:
        details.append(f"**Protokoll:** `{protocol}`")
    if raw_code:
        details.append(f"**Rohcode:** `{raw_code}`")

    details.append(
        "**Automation YAML:**\n\n"
        "```yaml\n"
        f"{yaml}\n"
        "```"
    )
    details.append(
        "Öffne **Einstellungen → Automationen & Szenen → Automation erstellen** "
        "und füge das YAML als neue Automation ein."
    )

    persistent_notification.async_create(
        hass,
        "\n\n".join(details),
        title="Light Manager Air Automation YAML",
        notification_id="light_manager_air_radio_automation_yaml",
    )


def _count_actuators(coordinator: LightManagerAirCoordinator) -> int:
    """Return the number of actuators loaded from the Light Manager XML."""
    return sum(len(zone.actuators) for zone in coordinator.zones)


def _format_sync_list(items: list[str] | tuple[str, ...] | None, limit: int = 10) -> list[str]:
    """Return a compact markdown list for sync notification sections."""
    values = [str(item) for item in (items or []) if item]
    if not values:
        return ["_Keine_"]
    shown = values[:limit]
    lines = [f"- {item}" for item in shown]
    remaining = len(values) - len(shown)
    if remaining > 0:
        lines.append(f"- … und {remaining} weitere")
    return lines


def _sync_summary_message(coordinator: LightManagerAirCoordinator, sync_stats: dict | None = None) -> str:
    """Build a human-readable sync summary for persistent notifications."""
    sync_stats = sync_stats or {}
    host = coordinator.entry.data.get("host") or getattr(coordinator.light_manager, "host", None)
    online = "Online" if getattr(coordinator, "last_update_success", True) else "Offline"

    added_devices = sync_stats.get("added_devices_list", [])
    added_entities = sync_stats.get("added_entities_list", [])
    removed_devices = sync_stats.get("removed_devices_list", [])
    removed_entities = sync_stats.get("removed_entities_list", [])
    changed = any((added_devices, added_entities, removed_devices, removed_entities))

    lines = [
        "Die aktuelle Konfiguration wurde vom Light Manager Air geladen.",
        "",
        f"**Status:** {online}",
    ]
    if host:
        lines.append(f"**IP/Host:** `{host}`")

    lines.extend([
        "",
        "## Änderungen",
    ])

    if changed:
        lines.extend(["", "### Neue Geräte/Zonen"])
        lines.extend(_format_sync_list(added_devices))
        lines.extend(["", "### Neue Entitäten"])
        lines.extend(_format_sync_list(added_entities))
        lines.extend(["", "### Entfernte Geräte/Zonen"])
        lines.extend(_format_sync_list(removed_devices))
        lines.extend(["", "### Entfernte Entitäten"])
        lines.extend(_format_sync_list(removed_entities))
    elif sync_stats.get("cleanup_skipped"):
        lines.extend(["", "Bereinigung ausgesetzt: Die Konfiguration konnte nicht zuverlässig bestätigt werden. Bitte später erneut synchronisieren."])
    else:
        lines.extend(["", "Keine Änderungen gefunden. Alle Geräte entsprechen der aktuellen AirStudio-Konfiguration."])

    if changed and sync_stats.get("cleanup_skipped"):
        lines.extend(["", "Bereinigung ausgesetzt: Die Konfiguration konnte nicht zuverlässig bestätigt werden. Bitte später erneut synchronisieren."])

    lines.extend([
        "",
        "## Gesamt",
        f"**Zonen:** {len(coordinator.zones)}",
        f"**Aktoren/Geräte:** {_count_actuators(coordinator)}",
        f"**Szenen:** {len(coordinator.scenes)}",
        f"**Marker:** {len(coordinator.markers)}",
        f"**Wetterkanäle:** {len(coordinator.weather_channels)}",
        "",
        "Synchronisation abgeschlossen; Bereinigung ausgesetzt." if sync_stats.get("cleanup_skipped") else "Synchronisation erfolgreich abgeschlossen.",
    ])
    return "\n".join(lines)

def _write_xml_debug_files(base_path: str, xml_text: str) -> tuple[str, str, int]:
    """Write the Light Manager XML debug files and return paths and size."""
    debug_dir = Path(base_path) / "light_manager_air" / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)

    latest_path = Path(base_path) / "light_manager_air" / "debug_config.xml"
    latest_path.parent.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    snapshot_path = debug_dir / f"config_{timestamp}.xml"

    latest_path.write_text(xml_text, encoding="utf-8")
    snapshot_path.write_text(xml_text, encoding="utf-8")
    return str(latest_path), str(snapshot_path), len(xml_text.encode("utf-8"))
