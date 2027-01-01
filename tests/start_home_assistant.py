"""Start the integration in a real Home Assistant, with an invented car and without a network.

test_startup.py runs this file in a process of its own: Home Assistant and Python report the
use of something outdated only once, often while a module is imported.

The answer is JSON: the entities of each platform and everything in the log from WARNING on.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import ExitStack
import inspect
import json
import logging
import sys
import tempfile
import time
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
import warnings


class _Log(logging.Handler):
    """Keep what somebody has to look at."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Take over a line."""
        self.lines.append(f"{record.levelname} {record.name}: {self.format(record)}")


LOG = _Log()


def _python_warning(message: Warning | str, category: type[Warning], filename: str, lineno: int, *_: Any) -> None:
    """Keep the warnings of Python about this integration, the others are not ours."""
    if "mbapi2020" in filename:
        LOG.lines.append(f"{category.__name__} {filename}:{lineno}: {message}")


# Before the imports below, they are part of what is checked
logging.getLogger().addHandler(LOG)
warnings.simplefilter("default")
warnings.showwarning = _python_warning

# Like homeassistant.bootstrap, which is not used here: without it the httpx client of the image
# platform imports this in the event loop, when Home Assistant stops.
import anyio._backends._asyncio  # noqa: E402, F401

from custom_components.mbapi2020 import app_version, coordinator, oauth, webapi, websocket  # noqa: E402
from custom_components.mbapi2020.const import (  # noqa: E402
    BUTTONS,
    CONF_FETCH_PICTURES,
    DOMAIN,
    LOCKS,
    SENSORS,
    BinarySensors,
    SensorConfigFields as scf,
)
from custom_components.mbapi2020.proto import vehicle_events_pb2  # noqa: E402
from homeassistant import block_async_io, config_entries, core, loader  # noqa: E402
from homeassistant.helpers import (  # noqa: E402
    area_registry as ar,
    category_registry as cr,
    device_registry as dr,
    entity,
    entity_registry as er,
    floor_registry as fr,
    frame,
    issue_registry as ir,
    label_registry as lr,
    restore_state,
    translation,
)

from .fixtures.build import SYNTH_VIN  # noqa: E402

REGISTRIES = (ar, cr, dr, er, fr, ir, lr, restore_state)
TIMESTAMP = 1798288384
CAR = {
    "vin": SYNTH_VIN,
    "fin": SYNTH_VIN,
    "licensePlate": "TEST",
    "isOwner": True,
    "salesRelatedInformation": {"baumuster": {"baumusterDescription": "Invented car"}},
}
FEATURES = {
    "variableOpenableWindow": True,
    **{
        config[scf.CAPABILITIES_LIST.value]: True
        for table in (BinarySensors, BUTTONS, LOCKS, SENSORS)
        for config in table.values()
        if config[scf.CAPABILITIES_LIST.value]
    },
}
COMMANDS = [
    {"commandName": name, "isAvailable": True, "parameters": None}
    for name in (
        "AUXHEAT_START",
        "AUXHEAT_STOP",
        "CHARGING_CONFIGURE",
        "WINDOWS_CLOSE",
        "WINDOWS_OPEN",
        "ZEV_PRECONDITIONING_START",
        "ZEV_PRECONDITIONING_STOP",
    )
] + [
    {
        "commandName": "BATTERY_MAX_SOC_CONFIGURE",
        "isAvailable": True,
        "parameters": [{"parameterName": "MAX_SOC", "minValue": 50, "maxValue": 100, "steps": 10}],
    }
]
# What the backend answers instead of the network
ANSWERS: dict[Any, dict[str, Any]] = {
    webapi.WebApi: {
        "_request": {},
        "get_user_info": {"assignedVehicles": [CAR]},
        "get_car_capabilities": {"features": FEATURES, "vehicle": {}},
        "get_car_capabilities_commands": {"commands": COMMANDS},
        "get_car_services": {
            "groups": [{"group": "Comfort", "services": [{"id": 669, "name": "Lock", "activationStatus": "ACTIVE"}]}]
        },
        "get_car_geofencing_violations": [],
        "get_charging_transactions": None,
        "get_car_p2b_data_via_rest": None,
    },
    oauth.Oauth: {"async_get_cached_token": {"access_token": "token"}},
    websocket.Websocket: {"async_stop": None},
    app_version.AppVersionManager: {"async_refresh": False},
}


def _status(full: bool) -> vehicle_events_pb2.PushMessage:
    """Return a status with every attribute there is, so that a car gets all entities."""
    message = vehicle_events_pb2.PushMessage()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    update.fin_or_vin = SYNTH_VIN
    update.full_update = full
    for field in update.DESCRIPTOR.fields:
        if field.message_type is not None and "metadata" in field.message_type.fields_by_name:
            attribute = getattr(update, field.name)
            attribute.metadata.timestamp.seconds = TIMESTAMP + (not full)
            value = field.message_type.fields_by_name.get("value")
            if value is not None and value.message_type is None and isinstance(attribute.value, (bool, int, float)):
                attribute.value = 1
    return message


async def _start(config_dir: str) -> core.HomeAssistant:
    """Return a Home Assistant with what the integration needs."""
    hass = core.HomeAssistant(config_dir)
    loader.async_setup(hass)
    if hasattr(frame, "async_setup"):
        frame.async_setup(hass)
    hass.config.skip_pip = True
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    entity.async_setup(hass)
    translation.async_setup(hass)
    for registry in REGISTRIES:
        if hasattr(registry, "async_setup"):
            registry.async_setup(hass)
    # Together, because they wait for each other
    await asyncio.gather(
        *(registry.async_load(hass) for registry in REGISTRIES), hass.config_entries.async_initialize()
    )
    hass.config.components.add("http")
    hass.http = Mock()
    hass.set_state(core.CoreState.running)
    return hass


def _entry() -> config_entries.ConfigEntry:
    """Return the config entry, its arguments depend on the version of Home Assistant."""
    values = {
        "version": 1,
        "minor_version": 1,
        "domain": DOMAIN,
        "title": "Test",
        "data": {"region": "Europe", "username": "user", "token": {"expires_at": time.time() + 9999}},
        "source": "user",
        "unique_id": "test",
        "options": {CONF_FETCH_PICTURES: True},
        "discovery_keys": MappingProxyType({}),
        "subentries_data": None,
    }
    known = inspect.signature(config_entries.ConfigEntry.__init__).parameters
    return config_entries.ConfigEntry(**{key: value for key, value in values.items() if key in known})


async def _run(config_dir: str) -> dict[str, Any]:
    """Start the integration, send an update, reload and unload it."""
    # Home Assistant does the same, it reports what blocks its event loop. In a test, which it
    # recognizes by the module unittest, it would leave out most of it, such as opening a file.
    block_async_io._IN_TESTS = False
    block_async_io.enable()
    hass = await _start(config_dir)
    entry = _entry()

    def entities() -> dict[str, int]:
        registered = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        states = [hass.states.get(item.entity_id) for item in registered]
        return dict(Counter(state.domain for state in states if state and state.state != "unavailable"))

    await hass.config_entries.async_add(entry)
    await hass.async_block_till_done()
    result: dict[str, Any] = {"state": entry.state.value, "entities": entities()}

    if entry.state is config_entries.ConfigEntryState.LOADED:
        hass.data[DOMAIN][entry.entry_id].client.on_data(_status(full=False))
        await hass.async_block_till_done()

        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        result["entities_after_reload"] = entities()

        await hass.config_entries.async_unload(entry.entry_id)
        result["state_after_unload"] = entry.state.value

    await hass.async_stop(force=True)
    return result


async def _connect(_self: Any, on_data: Any = None) -> None:
    """Answer a new connection like the backend, with the full status of the car."""
    on_data(_status(full=True))


def main() -> None:
    """Run it and print the result."""
    with ExitStack() as stack, tempfile.TemporaryDirectory() as config_dir:
        for target, methods in ANSWERS.items():
            for name, answer in methods.items():
                stack.enter_context(patch.object(target, name, AsyncMock(return_value=answer)))
        stack.enter_context(patch.object(websocket.Websocket, "async_connect", _connect))
        stack.enter_context(patch.object(coordinator, "async_get_clientsession", lambda *args, **kwargs: None))
        result = asyncio.run(_run(config_dir))
        # Before the folder is deleted, the detection of blocking calls would report that as well
        json.dump({**result, "log": LOG.lines}, sys.stdout)


if __name__ == "__main__":
    main()
