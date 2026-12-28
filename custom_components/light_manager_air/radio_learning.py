"""Radio learning service handlers and event listener."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.components import persistent_notification
from .const import ATTR_ENTRY_ID, DOMAIN, ATTR_TIMEOUT, ATTR_CODE
from .coordinator import RADIO_SIGNAL_EVENT

from .diagnostic_helpers import _parse_radio_code, _create_radio_automation_notification


def _build_radio_learning_handlers(hass: HomeAssistant, entry: ConfigEntry, get_service_coordinator):
    """Build the learning services and register the single radio event listener."""
    def _clear_radio_learning() -> None:
        learn_state = hass.data[DOMAIN].get("radio_learning")
        if not learn_state:
            return
        unsub = learn_state.get("unsub_timeout")
        if unsub:
            unsub()
        hass.data[DOMAIN]["radio_learning"] = None

    @callback
    def _async_radio_learning_timeout(_now) -> None:
        learn_state = hass.data[DOMAIN].get("radio_learning")
        if not learn_state:
            return
        persistent_notification.async_create(
            hass,
            "Es wurde innerhalb der Wartezeit kein Funksignal empfangen.",
            title="Light Manager Air Lernmodus",
            notification_id="light_manager_air_radio_learning",
        )
        _clear_radio_learning()

    @callback
    def _async_radio_learning_event(event) -> None:
        learn_state = hass.data[DOMAIN].get("radio_learning")
        if not learn_state:
            return
        code = event.data.get("code", "unknown")
        protocol, raw_code = _parse_radio_code(code)
        learned_data = {
            "code": code,
            "protocol": protocol,
            "raw_code": raw_code,
        }
        hass.data[DOMAIN]["last_learned_radio_signal"] = learned_data

        details = [f"**Code:** `{code}`"]
        if protocol:
            details.append(f"**Protokoll:** `{protocol}`")
        if raw_code:
            details.append(f"**Rohcode:** `{raw_code}`")
        details.append(
            "Das fertige Automation-YAML wurde in einer zweiten Benachrichtigung erstellt. "
            "Du kannst außerdem den Service `light_manager_air.show_radio_automation_yaml` nutzen."
        )

        persistent_notification.async_create(
            hass,
            "\n\n".join(details),
            title="Light Manager Air Funksignal gelernt",
            notification_id="light_manager_air_radio_learning",
        )
        _create_radio_automation_notification(hass, code, protocol, raw_code)

        hass.bus.async_fire(f"{DOMAIN}_radio_signal_learned", learned_data)
        _clear_radio_learning()

    async def _async_handle_start_radio_learning_service(call):
        get_service_coordinator(call.data.get(ATTR_ENTRY_ID))
        _clear_radio_learning()
        timeout = call.data.get(ATTR_TIMEOUT, 30)
        hass.data[DOMAIN]["radio_learning"] = {
            "entry_id": call.data.get(ATTR_ENTRY_ID, entry.entry_id),
            "unsub_timeout": async_call_later(hass, timeout, _async_radio_learning_timeout),
        }
        persistent_notification.async_create(
            hass,
            f"Lernmodus aktiv. Drücke jetzt innerhalb von {timeout} Sekunden eine Taste auf der Funkfernbedienung.",
            title="Light Manager Air Lernmodus",
            notification_id="light_manager_air_radio_learning",
        )

    if not hass.data[DOMAIN].get("radio_learning_listener_registered"):
        hass.bus.async_listen(RADIO_SIGNAL_EVENT, _async_radio_learning_event)
        hass.data[DOMAIN]["radio_learning_listener_registered"] = True

    async def _async_handle_show_radio_automation_yaml_service(call):
        code = call.data.get(ATTR_CODE)
        protocol = None
        raw_code = None
        if not code:
            learned_data = hass.data[DOMAIN].get("last_learned_radio_signal") or {}
            code = learned_data.get("code")
            protocol = learned_data.get("protocol")
            raw_code = learned_data.get("raw_code")
        else:
            protocol, raw_code = _parse_radio_code(code)

        if not code:
            raise HomeAssistantError("No learned radio signal available yet")

        _create_radio_automation_notification(hass, code, protocol, raw_code)

    return _async_handle_start_radio_learning_service, _async_handle_show_radio_automation_yaml_service
