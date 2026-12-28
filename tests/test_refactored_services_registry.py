"""Regression tests for the separated registry and service handlers."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

root = Path(__file__).resolve().parents[1] / "custom_components" / "light_manager_air"


def load_functions(filename, names, scope, *, skip_local_imports=False):
    """Load selected functions with offline Home Assistant stubs."""
    tree = ast.parse((root / filename).read_text())
    functions = [node for node in tree.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name in names]
    assert len(functions) == len(names)
    for node in functions:
        node.returns = None
        for arg in node.args.args:
            arg.annotation = None
        if skip_local_imports:
            node.body = [statement for statement in node.body
                         if not isinstance(statement, ast.ImportFrom)]
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(root / filename), "exec"), scope)
    return scope


def test_entity_description_map_is_the_single_source_of_registry_keys():
    """Cover, light, switch, buttons, scene, weather and external cover IDs agree."""
    scope = {
        "DOMAIN": "light_manager_air",
        "CONF_COVER_TIMINGS": "timings", "CONF_ENTITY_ID": "entity",
        "CONF_EXTERNAL_ENTITY": "external", "CONF_IGNORED_SCENE_ZONE": "scenes",
        "LightManagerAirBaseEntity": SimpleNamespace(is_zone_ignored=lambda zone, hass: zone == "ignored"),
        "_BASIC_NAMES": {"on", "off"},
        "LightManagerAirCover": SimpleNamespace(check_actuator=lambda a, z, h: a.type == "cover"),
        "LightManagerAirLight": SimpleNamespace(check_actuator=lambda a, z, h: a.type == "light"),
        "LightManagerAirSwitch": SimpleNamespace(check_actuator=lambda a, z, h: a.type == "switch"),
        "is_single_action_actuator": lambda a: a.type == "single",
        "command_name": lambda c: c.name,
    }
    load_functions("registry_sync.py", {
        "_expected_entity_labels", "_expected_entity_registry_keys",
        "_expected_zone_device_labels", "_expected_device_identifiers",
    }, scope, skip_local_imports=True)

    def actuator(name, kind, commands=()):
        return SimpleNamespace(name=name, type=kind, commands=[SimpleNamespace(name=c) for c in commands])

    coordinator = SimpleNamespace(
        device_id="device", light_manager=SimpleNamespace(mac_address="mac"),
        zones=[
            SimpleNamespace(name="Room", actuators=[
                actuator("blind", "cover"), actuator("lamp", "light"),
                actuator("plug", "switch"), actuator("pulse", "single"),
                actuator("remote", "other", ("on", "30%", "custom")),
            ]),
            SimpleNamespace(name="ignored", actuators=[actuator("hidden", "cover")]),
        ],
        markers=[SimpleNamespace(marker_id=2)],
        weather_channels=[
            SimpleNamespace(weather_id=1, channel_id=1),
            SimpleNamespace(weather_id=None, channel_id=2, temperature=0, humidity=50),
            SimpleNamespace(weather_id=None, channel_id=3, temperature="", humidity=None),
        ],
        scenes=[SimpleNamespace(name="Evening")],
    )
    hass = SimpleNamespace(data={"light_manager_air": {"timings": [{"external": True, "entity": "cover.external"}]}})
    labels = scope["_expected_entity_labels"](hass, coordinator)
    assert scope["_expected_entity_registry_keys"](hass, coordinator) == set(labels)
    assert len(labels) == 25
    assert {key: labels[key] for key in [
        ("cover", "device_Room_blind"), ("light", "device_Room_light_lamp"),
        ("switch", "device_Room_plug"), ("button", "device_action_button_Room_pulse"),
        ("button", "device_button_Room_remote_2_custom"), ("scene", "device_scene_Evening"),
        ("button", "device_scene_button_0_Evening"), ("switch", "device_marker_2"),
        ("weather", "device_weather_1"), ("sensor", "device_temperature_2"),
        ("sensor", "device_humidity_2"), ("cover", "light_manager_air_cover_cover_external"),
    ]} == {
        ("cover", "device_Room_blind"): "Room → blind",
        ("light", "device_Room_light_lamp"): "Room → lamp",
        ("switch", "device_Room_plug"): "Room → plug",
        ("button", "device_action_button_Room_pulse"): "Room → pulse",
        ("button", "device_button_Room_remote_2_custom"): "Room → remote → custom",
        ("scene", "device_scene_Evening"): "Evening",
        ("button", "device_scene_button_0_Evening"): "Evening",
        ("switch", "device_marker_2"): "Marker 2",
        ("weather", "device_weather_1"): "Weather 1",
        ("sensor", "device_temperature_2"): "Temperature 2",
        ("sensor", "device_humidity_2"): "Humidity 2",
        ("cover", "light_manager_air_cover_cover_external"): "cover.external",
    }
    assert scope["_expected_device_identifiers"](hass, coordinator) == {
        ("light_manager_air", "mac"), ("light_manager_air", "mac_markers"),
        ("light_manager_air", "mac_Room"), ("light_manager_air", "device_Room"),
    }


def test_services_register_once_and_dispatch_commands_in_order():
    """Keep the original services, schemas and acknowledged-command refresh."""
    service_names = ("RELOAD_FIXTURES", "SEND_COMMAND", "SEND_RAW_COMMAND",
                     "START_RADIO_LEARNING", "SHOW_RADIO_AUTOMATION_YAML", "EXPORT_XML")
    scope = {"DOMAIN": "light_manager_air", "_build_radio_learning_handlers": Mock(return_value=(AsyncMock(), AsyncMock()))}
    for name in service_names:
        scope["SERVICE_" + name] = name.lower()
        scope[name + "_SERVICE_SCHEMA"] = object()
    for name in ("ENTRY_ID", "ZONE", "ACTUATOR", "COMMAND", "COMMAND_INDEX", "PAYLOAD"):
        scope["ATTR_" + name] = name.lower()
    load_functions("service_handlers.py", {"register_services"}, scope)

    captured, order = {}, []
    def register(domain, name, handler, *, schema):
        assert domain == "light_manager_air"
        captured[name] = (handler, schema)
    async def executor(fn, *args):
        return fn(*args)
    async def refresh():
        order.append("refresh")
    command = SimpleNamespace(name="Heller", call=lambda: order.append("send"))
    raw = SimpleNamespace(send_raw_command=lambda payload: order.append(payload))
    coordinator = SimpleNamespace(
        zones=[SimpleNamespace(name="WZ", actuators=[SimpleNamespace(name="Lamp", commands=[command])])],
        async_refresh_after_command=refresh, light_manager=raw,
    )
    hass = SimpleNamespace(
        data={"light_manager_air": {"entry": coordinator}},
        services=SimpleNamespace(has_service=lambda domain, name: name in captured, async_register=register),
        async_add_executor_job=executor,
    )
    entry = SimpleNamespace(entry_id="entry")
    scope["register_services"](hass, entry)
    original = dict(captured)
    scope["register_services"](hass, entry)
    assert captured == original
    assert tuple(captured) == tuple(n.lower() for n in service_names)
    for name in service_names:
        assert captured[name.lower()][1] is scope[name + "_SERVICE_SCHEMA"]
    asyncio.run(captured["send_command"][0](SimpleNamespace(data={"zone": "WZ", "actuator": "Lamp", "command": "heller"})))
    asyncio.run(captured["send_raw_command"][0](SimpleNamespace(data={"payload": "test"})))
    assert order == ["send", "refresh", "test", "refresh"]
