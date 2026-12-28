"""Data of the car the integration does not know yet ends up in a report the user can check."""

from __future__ import annotations

import asyncio
import base64
import json
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from custom_components.mbapi2020 import repairs, unknown_data
from custom_components.mbapi2020.proto import vehicle_events_pb2
from custom_components.mbapi2020.proto_diag import KNOWN_UNDEFINED_FIELDS
from custom_components.mbapi2020.unknown_data import VEHICLE_PATH, UnknownData, find_unknown_data
from homeassistant.helpers import issue_registry as ir

from .conftest import REPO_ROOT, SYNTH_PLATE, SYNTH_VIN, make_client
from .fixtures.build import build_vehicle_status_updates

NEW_FIELD = 1000
TRACKER = "https://github.com/someone/fork/issues"
LATITUDE = 47.123456
LONGITUDE = 8.654321
SECONDS = 1798313086


def varint(value: int) -> bytes:
    """Encode a varint."""
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*out, value])


def field(number: int, value: float | bytes | str) -> bytes:
    """Encode a field: int, float as a double, text and message."""
    if isinstance(value, float):
        return varint(number << 3 | 1) + struct.pack("<d", value)
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def make_car_client(**kwargs):
    """Return a client with a car at a known place."""
    client = make_client(**kwargs)
    client.cars[SYNTH_VIN] = SimpleNamespace(
        licenseplate=SYNTH_PLATE,
        masterdata={"fin": SYNTH_VIN, "vin": SYNTH_VIN},
        baumuster_description="GLC 400",
        vehicle_information={"baumuster": "540632", "headUnitSoftwareVersionRaw": "2.5.0"},
        location=SimpleNamespace(
            positionLat=SimpleNamespace(value=LATITUDE), positionLong=SimpleNamespace(value=LONGITUDE)
        ),
    )
    return client


def message_with(raw: bytes = b"", **values: int):
    """Return a message of the car with unknown fields and with values of known fields."""
    message = build_vehicle_status_updates()
    update = message.vehicle_status_updates.vehicle_status_updates[SYNTH_VIN]
    for name, value in values.items():
        getattr(update, name).value = value
    update.MergeFromString(raw)
    received = vehicle_events_pb2.PushMessage()
    received.ParseFromString(message.SerializeToString())
    return received


def content_of(value: float | bytes | str) -> str:
    """Return how the content of a new field is shown."""
    (finding,) = find_unknown_data(make_car_client(), message_with(field(NEW_FIELD, value)))
    return finding.content


def test_known_data_is_no_finding() -> None:
    """A message without anything new raises nothing, nor do the fields known to be undefined."""
    known = b"".join(field(number, field(2, 1)) for number in KNOWN_UNDEFINED_FIELDS[VEHICLE_PATH])

    assert find_unknown_data(make_car_client(), message_with(known, chargingstatus=3)) == []


def test_new_field_and_new_value() -> None:
    """A new field is named by its number, a new value by the field."""
    findings = find_unknown_data(make_car_client(), message_with(field(NEW_FIELD, field(1, 7)), chargingstatus=99))

    assert [(f.name, f.kind, f.content) for f in findings] == [
        ("field 1000", "new field (length-delimited)", "{1: 7}"),
        ("chargingstatus.value", "new value (Chargingstatus)", "99"),
    ]
    assert findings[0].vehicle == "GLC 400, type 540632, head unit software 2.5.0, region Europe"


def test_ignored_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """The maintainers can switch off the report of a value for everybody, others stay."""
    monkeypatch.setitem(unknown_data.IGNORED_VALUES, "Chargingstatus", frozenset({99}))

    assert find_unknown_data(make_car_client(), message_with(chargingstatus=99)) == []
    assert len(find_unknown_data(make_car_client(), message_with(chargingstatus=98))) == 1


def test_excluded_car_is_not_checked() -> None:
    """The user does not want to see anything of an excluded car."""
    client = make_car_client(excluded_cars=[SYNTH_VIN])

    assert find_unknown_data(client, message_with(field(NEW_FIELD, 1))) == []


def test_new_type_of_message() -> None:
    """A message type without a definition is reported with its field number."""
    message = vehicle_events_pb2.PushMessage()
    message.ParseFromString(field(99, field(1, SYNTH_VIN)))

    (finding,) = find_unknown_data(make_car_client(), message)

    assert (finding.name, finding.kind) == ("field 99", "new message (length-delimited)")
    assert SYNTH_VIN not in finding.content


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (17, "17"),
        ((1 << 64) - 5, "-5"),
        (21.5, "21.5"),
        (23.900000000000006, "23.9"),
        # Zeros and a 1 in place of the decimals, their number is the real one
        (21.388, "21.001 (decimals hidden)"),
        (23.988000000000003, "23.001 (decimals hidden)"),
        (-21.9876, "-21.0001 (decimals hidden)"),
        (0.1234567, "0.0000001 (decimals hidden)"),
        ("ECO_PLUS", '"ECO_PLUS"'),
        ("active", '"active"'),
        (field(1, field(1, 2)) + field(2, "Comfort"), '{1: {1: 2}, 2: "Comfort"}'),
        (b"", "(empty)"),
    ],
)
def test_content_is_shown(value: float | bytes | str, shown: str) -> None:
    """States, readings, texts and nested messages are readable."""
    assert content_of(value) == shown


def test_decimals_of_a_number_with_half_the_precision() -> None:
    """A float has about seven digits, the rest is not from the car."""
    number = varint(NEW_FIELD << 3 | 5) + struct.pack("<f", 21.388)

    (finding,) = find_unknown_data(make_car_client(), message_with(number))

    assert finding.content == "21.001 (decimals hidden)"


@pytest.mark.parametrize(
    ("position", "value", "shown"),
    [
        # Looks like a reading with three decimals
        (47.12300001, 47.12300001, "(location hidden)"),
        (47.12, 47.12, "(location hidden)"),
        (-0.12700001, -0.12700001, "(location hidden)"),
        # Another place, near and far
        (47.12300001, 47.35600001, "(location hidden)"),
        (47.12300001, 52.52000001, "52.00000001 (decimals hidden)"),
        (47.12300001, 52.51700001, "52.00000001 (decimals hidden)"),
        # Readings of a car at this place
        (47.12300001, 47, "47.0"),
        (47.12300001, 46.5, "46.5"),
        (47.12300001, 21.38, "21.38"),
    ],
)
def test_position_close_to_a_round_number(position: float, value: float, shown: str) -> None:
    """A position with few decimals is still a position."""
    client = make_car_client()
    client.cars[SYNTH_VIN].location.positionLat.value = position

    (finding,) = find_unknown_data(client, message_with(field(NEW_FIELD, float(value))))

    assert finding.content.strip("`") == shown


@pytest.mark.parametrize("longitude", [0, 0.004])
def test_small_numbers_are_no_location(longitude: float) -> None:
    """Neither for a car without a position nor for one next to the prime meridian."""
    client = make_car_client()
    client.cars[SYNTH_VIN].location.positionLong.value = longitude

    (finding,) = find_unknown_data(client, message_with(field(NEW_FIELD, 3)))

    assert finding.content == "3"


@pytest.mark.parametrize(
    "value",
    [
        SYNTH_VIN,
        SYNTH_VIN.lower(),
        SYNTH_VIN[-6:],
        f"car {SYNTH_VIN} parked",
        SYNTH_PLATE,
        SYNTH_PLATE.replace("-", " "),
        SYNTH_PLATE.replace("-", "").replace(" ", ""),
        base64.b64encode(SYNTH_VIN.encode()).decode(),
        "someone@example.com",
        "+41 79 123 45 67",
        "6f1c2b1e-0c1d-4a53-9b43-1d1b2f6f7a10",
        "2026-12-26T19:35:00Z",
        f"{LATITUDE},{LONGITUDE}",
        LATITUDE,
        LONGITUDE,
        46.987654,
        int(LATITUDE * 1e3),
        int(LONGITUDE * 1e5),
        int(LATITUDE * 1e6),
        SECONDS,
        SECONDS * 1000,
        1234567890123,
        b"\x00\xff\xfe\x01",
    ],
)
@pytest.mark.parametrize("nested", [False, True])
def test_content_is_hidden(value: float | bytes | str, nested: bool) -> None:
    """Nothing that identifies the car, the user, a place or a time gets into the report."""
    shown = content_of(field(1, value) if nested else value)

    for secret in (
        SYNTH_VIN,
        SYNTH_VIN[-6:],
        SYNTH_PLATE,
        "example.com",
        "123 45",
        "6f1c2b1e",
        "19:35",
        "47.1",
        "8.65",
    ):
        assert secret.lower() not in shown.lower()
    assert "hidden" in shown or "left out" in shown


class FakeStore:
    """Storage in memory."""

    saved: dict | None = None

    def __init__(self, *args) -> None:
        """Take the arguments of the store."""

    async def async_load(self) -> dict | None:
        """Return what was saved."""
        return FakeStore.saved

    async def async_save(self, data: dict) -> None:
        """Save as the store does, so only JSON works."""
        FakeStore.saved = json.loads(json.dumps(data))


@pytest.fixture
def issues(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """Return the repair issues."""
    found: dict[str, dict] = {}
    FakeStore.saved = None
    registry = SimpleNamespace(async_get_issue=lambda domain, issue_id: found.get(issue_id))
    monkeypatch.setattr(unknown_data, "Store", FakeStore)
    monkeypatch.setattr(ir, "async_get", lambda hass: registry)
    monkeypatch.setattr(ir, "async_create_issue", lambda hass, domain, issue_id, **kw: found.update({issue_id: kw}))
    monkeypatch.setattr(ir, "async_delete_issue", lambda hass, domain, issue_id: found.pop(issue_id, None))
    return found


def findings_of(*numbers: int, value: float | bytes | str = 1) -> list[unknown_data.Finding]:
    """Return findings of new fields."""
    raw = b"".join(field(number, value) for number in numbers)
    return find_unknown_data(make_car_client(), message_with(raw))


async def make_flow(monkeypatch: pytest.MonkeyPatch) -> tuple[UnknownData, repairs.UnknownDataFixFlow]:
    """Return the unknown data and the fix flow."""
    hass = SimpleNamespace(data={})
    data = unknown_data.async_get_unknown_data(hass)
    await data.async_load()
    monkeypatch.setattr(
        repairs,
        "async_get_integration",
        AsyncMock(return_value=SimpleNamespace(version="1.2.3", issue_tracker=TRACKER)),
    )
    flow = await repairs.async_create_fix_flow(hass, unknown_data.UNKNOWN_DATA)
    flow.hass = hass
    return data, flow


def test_report_is_what_the_user_has_seen(issues: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """The link carries exactly the text of the dialog, and only that counts as reported."""

    async def run() -> None:
        data, flow = await make_flow(monkeypatch)
        data.async_add(findings_of(1000, 1001))
        assert issues[unknown_data.UNKNOWN_DATA]["translation_placeholders"] == {"count": "2"}

        shown = (await flow.async_step_report())["description_placeholders"]
        sent = parse_qs(urlsplit(shown["report_url"]).query)
        assert shown["report_url"].startswith(f"{TRACKER}/new?")
        assert shown["existing_url"].startswith(f"{TRACKER}?")
        assert sent["data"] == [shown["data"]]
        assert sent["vehicle"] == [shown["vehicle"]]
        assert sent["title"] == ["New data: field 1000, field 1001"]
        assert "mbapi2020 1.2.3" in shown["vehicle"]

        data.async_add(findings_of(1002))
        await flow.async_step_report({})
        assert [finding.name for finding in data.pending] == ["field 1002"]

    asyncio.run(run())


def test_ignored_data_does_not_come_back(issues: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not after a restart either, but other new data raises the issue again."""

    async def run() -> None:
        data, flow = await make_flow(monkeypatch)
        data.async_add(findings_of(1000))
        await flow.async_step_ignore()
        assert issues == {}

        restarted, _ = await make_flow(monkeypatch)
        restarted.async_add(findings_of(1000))
        assert issues == {}
        restarted.async_add(findings_of(1000, 1001))
        assert issues[unknown_data.UNKNOWN_DATA]["translation_placeholders"] == {"count": "1"}

    asyncio.run(run())


def test_long_report_fits_into_a_link(issues: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """What does not fit stays for the next report."""

    async def run() -> None:
        data, flow = await make_flow(monkeypatch)
        data.async_add(findings_of(*range(1000, 1100), value="word " * 100))

        shown = (await flow.async_step_report())["description_placeholders"]
        assert len(shown["report_url"]) <= unknown_data.MAX_URL_LENGTH
        await flow.async_step_report({})
        assert 0 < len(data.pending) < 100

    asyncio.run(run())


def test_content_replaces_an_empty_one(issues: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """A field that first came without a value is shown with it later."""

    async def run() -> None:
        data, _ = await make_flow(monkeypatch)
        data.async_add(findings_of(1000, value=b""))
        data.async_add(findings_of(1000, value=field(1, 5) + field(2, "Comfort")))

        assert [finding.content for finding in data.pending] == ['{1: 5, 2: "Comfort"}']

    asyncio.run(run())


def test_only_with_the_option(issues: dict) -> None:
    """Off by default, and switching it off removes the message."""

    async def run() -> None:
        hass = SimpleNamespace(data={})
        data = unknown_data.async_get_unknown_data(hass)
        await data.async_load()
        client = make_car_client()
        client.config_entry.entry_id = "entry"
        message = message_with(field(1000, 1))

        unknown_data.async_check_message(hass, client, message)
        assert issues == {}
        client.config_entry.options["report_unknown_data"] = True
        unknown_data.async_check_message(hass, client, message)
        assert unknown_data.UNKNOWN_DATA in issues

        # Another account does not take the message away
        data.async_forget("other entry")
        assert unknown_data.UNKNOWN_DATA in issues
        data.async_forget("entry")
        assert issues == {}
        assert data.pending == []

    asyncio.run(run())


def test_existing_reports_are_found_by_the_label_of_the_form() -> None:
    """The link would show no report at all with another label than the form sets."""
    form = (REPO_ROOT / ".github/ISSUE_TEMPLATE" / unknown_data.REPORT_TEMPLATE).read_text("utf-8")
    query = parse_qs(urlsplit(unknown_data.existing_reports_url(TRACKER)).query)["q"]

    assert f'labels: ["{unknown_data.REPORT_LABEL}"]' in form
    assert query == ['is:issue label:"new data"']


def test_table_cannot_be_broken() -> None:
    """The content is text from outside, it must not become a link or a mention."""
    assert unknown_data._cell('"a|b`@someone`\n<b>"') == '`"a b @someone b "`'


def test_message_is_processed_when_the_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """The report is an extra."""
    monkeypatch.setattr(unknown_data, "find_unknown_data", lambda *args: 1 / 0)

    client = make_client()
    client.config_entry.options["report_unknown_data"] = True
    client.config_entry.entry_id = "entry"

    unknown_data.async_check_message(SimpleNamespace(data={}), client, message_with())


def test_form_has_the_fields_of_the_link() -> None:
    """GitHub fills in a field of the form by its id."""
    form = yaml.safe_load(
        (REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / unknown_data.REPORT_TEMPLATE).read_text(encoding="utf-8")
    )

    assert {"vehicle", "data"} <= {part.get("id") for part in form["body"]}
    assert form["title"].startswith(unknown_data.REPORT_TITLE)
