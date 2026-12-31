"""Data of the cars this integration does not know yet, as a report the user can check and send.

Off unless the user switches on the option CONF_REPORT_UNKNOWN_DATA.

A new field arrives as a number without a name, a new state as a number of a known
field. A repair issue tells the user, and its fix flow (see repairs.py) shows exactly
what a pre-filled GitHub issue contains. Nothing is sent without the user.

The report is public, so what can identify the user is hidden: the VIN, the license
plate, the location, times and long numbers. Content that is neither a readable number
nor a readable text is left out, because the user could not check it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
import re
import struct
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import CONF_REPORT_UNKNOWN_DATA, DOMAIN, LOGGER
from .proto_diag import KNOWN_UNDEFINED_FIELDS, iter_wire_fields, unknown_wire_fields

if TYPE_CHECKING:
    from .client import Client

UNKNOWN_DATA = "unknown_data"
VEHICLE_PATH = "proto.PushMessage.vehicle_status_updates.vehicle_status_updates.value"

# Data nobody has to report, for example because it is of no use to an entity. Maintained here:
# new fields by number in proto_diag.KNOWN_UNDEFINED_FIELDS, new values of a known field by
# the name of its enum, as in the report without the "proto.":
#     "Chargingstatus": frozenset({17}),
IGNORED_VALUES: dict[str, frozenset[int]] = {}

REPORT_TITLE = "New data"
REPORT_TEMPLATE = "unknown_data.yml"
# Set by the template, the label has to exist in the repository
REPORT_LABEL = "new data"
# GitHub refuses a URL above about 8 KB, browsers can be stricter
MAX_URL_LENGTH = 6500
MAX_CONTENT_LENGTH = 200
MAX_DEPTH = 5

LOCATION_HIDDEN = "(location hidden)"
TIME_HIDDEN = "(time hidden)"
NOT_READABLE = "(not readable, left out)"

# 2020 to 2040, in seconds
_TIMESTAMPS = range(1577836800, 2208988800)
_WORDS = re.compile(r"[\w .,:;/+@()#%&'\"!?=*-]{3,}")
_HIDDEN_TEXT = (
    (re.compile(r"[^\s@]+@[^\s@]+"), "(e-mail hidden)"),
    (re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b", re.IGNORECASE), "(VIN hidden)"),
    (re.compile(r"\d{4}-\d\d-\d\d(?:[T ][\d:.]+Z?)?"), TIME_HIDDEN),
    (re.compile(r"-?\d{1,3}[.,]\d{4,}"), LOCATION_HIDDEN),
    (re.compile(r"(?=[\w-]*\d)[\w-]{20,}"), "(identifier hidden)"),
    (re.compile(r"\d(?:[\s/-]?\d){5,}"), "(long number hidden)"),
)


@dataclass(frozen=True)
class Finding:
    """A new field or a new value of a known field."""

    key: str
    name: str
    kind: str
    content: str
    vehicle: str
    entry_id: str | None = None


@dataclass(frozen=True)
class Report:
    """What the user gets to see, and the link that carries exactly this to GitHub."""

    keys: frozenset[str]
    data: str
    vehicle: str
    url: str


class Privacy:
    """Describe content without what is known to identify the user."""

    def __init__(self, identifiers: Iterable[str], coordinates: Iterable[float]) -> None:
        """Initialize with the VINs and license plates, and the coordinates of the cars."""
        # A car without a position has 0
        self._coordinates = tuple(coordinate for coordinate in coordinates if coordinate)
        self._identifiers = [
            # A license plate is written with and without separators
            re.compile(r"[\s-]*".join(map(re.escape, re.sub(r"[\s-]", "", identifier))), re.IGNORECASE)
            for identifier in sorted(set(identifiers), key=len, reverse=True)
            if len(re.sub(r"[\s-]", "", identifier)) >= 3
        ]

    @classmethod
    def of_client(cls, client: Client) -> Privacy:
        """Return the rules for all cars of an account."""
        identifiers: set[str] = set()
        coordinates: list[float] = []
        for vin, car in client.cars.items():
            masterdata = getattr(car, "masterdata", None) or {}
            for value in (vin, getattr(car, "licenseplate", None), masterdata.get("fin"), masterdata.get("vin")):
                if isinstance(value, str) and value:
                    identifiers.add(value)
                    if len(value) == 17:
                        # The serial number alone still identifies the car
                        identifiers.add(value[-6:])
            for name in ("positionLat", "positionLong"):
                value = getattr(getattr(getattr(car, "location", None), name, None), "value", None)
                try:
                    coordinates.append(float(value))
                except (TypeError, ValueError):
                    continue
        return cls(identifiers, coordinates)

    def _is_location(self, value: float, tolerance: float) -> bool:
        return any(abs(value - coordinate) < tolerance for coordinate in self._coordinates)

    def integer(self, value: int) -> str:
        """Describe an integer: short ones are states or readings, long ones can be identifiers."""
        if value >= 1 << 63:
            value -= 1 << 64
        if value in _TIMESTAMPS or value // 1000 in _TIMESTAMPS:
            return TIME_HIDDEN
        if abs(value) >= 1000 and any(self._is_location(value / scale, 0.01) for scale in (1000, 10000, 100000)):
            return LOCATION_HIDDEN
        if abs(value) >= 1_000_000:
            return f"(number with {len(str(abs(value)))} digits hidden)"
        return str(value)

    def decimal(self, value: float, tolerance: float = 1e-9) -> str:
        """Describe a decimal number, one as precise as a coordinate only by its length.

        The tolerance is the accuracy of the number: 21.388 can arrive as 21.388000000000002.
        """
        if value != 0 and not 1e-6 < abs(value) < 1e6:
            return NOT_READABLE
        # First, as a coordinate can have few decimals as well
        if abs(value) >= 1 and value != round(value) and self._is_location(value, 0.01):
            return LOCATION_HIDDEN
        # A third decimal would show any other place, such as a destination, to about 100 m
        if abs(value - round(value, 2)) < tolerance:
            return str(round(value, 2))
        if self._is_location(value, 1):
            return LOCATION_HIDDEN
        # The decimals are replaced by zeros and a 1, so that their number is still known: 21.388 is 21.001
        length = next((n for n in range(3, 10) if abs(value - round(value, n)) < tolerance), 10)
        return f"{'-' if value < 0 else ''}{int(abs(value))}.{'1':0>{length}} (decimals hidden)"

    def text(self, value: str) -> str:
        """Describe a text."""
        for identifier in self._identifiers:
            value = identifier.sub("(identifier hidden)", value)
        for pattern, replacement in _HIDDEN_TEXT:
            value = pattern.sub(replacement, value)
        return f'"{value}"'

    def content(self, wire: str, sample: bytes | int | None, depth: int = 0) -> str:
        """Describe the content of a field from the wire."""
        if isinstance(sample, int):
            return self.integer(sample)
        if sample is None:
            return NOT_READABLE
        if wire == "fixed64":
            return self.decimal(struct.unpack("<d", sample)[0]) if len(sample) == 8 else NOT_READABLE
        if wire == "fixed32":
            return (
                self.decimal(number := struct.unpack("<f", sample)[0], abs(number) * 1e-7)
                if len(sample) == 4
                else NOT_READABLE
            )
        if not sample:
            return "(empty)"

        try:
            text = sample.decode()
        except UnicodeDecodeError:
            text = ""
        if _WORDS.fullmatch(text):
            return self.text(text)

        if depth < MAX_DEPTH and (fields := iter_wire_fields(sample)):
            return "{" + ", ".join(f"{num}: {self.content(w, s, depth + 1)}" for num, w, s in fields) + "}"
        return NOT_READABLE


def _unknown_values(message: Any, path: str) -> Iterator[tuple[str, str, int]]:
    """Yield path, enum name and number of each value a known field does not define."""
    for field, value in message.ListFields():
        here = f"{path}.{field.name}" if path else field.name
        if hasattr(value, "values"):
            items = value.values()
        else:
            items = value if hasattr(value, "append") else [value]
        for item in items:
            if field.enum_type is not None:
                if item not in field.enum_type.values_by_number:
                    yield here, field.enum_type.full_name, item
            elif hasattr(item, "ListFields"):
                yield from _unknown_values(item, here)


def _describe_vehicle(car: Any, region: str) -> str:
    """Return what tells the type and the software of a car, nothing that tells which one it is."""
    information = getattr(car, "vehicle_information", None) or {}
    parts = [str(getattr(car, "baumuster_description", "") or "unknown model")]
    for name, key in (
        ("type", "baumuster"),
        ("model year code", "modelYearCode"),
        ("architecture", "starArchitecture"),
        ("head unit", "headUnitType"),
        ("head unit software", "headUnitSoftwareVersionRaw"),
        ("MB.OS", "mbOsVersion"),
        ("TCU", "tcuType"),
    ):
        if value := information.get(key):
            parts.append(f"{name} {value}")
    return ", ".join([*parts, f"region {region}"])


def _cell(text: str) -> str:
    """Return a text as code in a cell of a Markdown table."""
    if len(text) > MAX_CONTENT_LENGTH:
        text = text[:MAX_CONTENT_LENGTH] + "…"
    return "`" + re.sub(r"[`|<>\\\s]+", " ", text) + "`"


def find_unknown_data(client: Client, message: Any) -> list[Finding]:
    """Return the unknown data of a message of the websocket, without the excluded cars."""
    privacy: Privacy | None = None
    findings: list[Finding] = []

    if message.WhichOneof("msg") == "vehicle_status_updates":
        parts = [
            (VEHICLE_PATH, update, _describe_vehicle(client.cars.get(vin), client._region))
            for vin, update in message.vehicle_status_updates.vehicle_status_updates.items()
            if vin not in client.excluded_cars
        ]
    else:
        parts = [(message.DESCRIPTOR.full_name, message, f"region {client._region}")]

    for root, part, vehicle in parts:
        # The parser keeps unknown fields and writes them back
        for path, number, wire, sample in unknown_wire_fields(part.SerializeToString(), part.DESCRIPTOR, root):
            if number in KNOWN_UNDEFINED_FIELDS.get(path, ()):
                continue
            privacy = privacy or Privacy.of_client(client)
            parent = path.removeprefix(root).lstrip(".")
            name = f"{parent}, field {number}" if parent else f"field {number}"
            kind = f"new field ({wire})" if root == VEHICLE_PATH else f"new message ({wire})"
            findings.append(Finding(f"{path}#{number}", name, kind, privacy.content(wire, sample), vehicle))

        # Many fields share an enum such as the status, one finding for it is enough
        findings.extend(
            Finding(f"{enum}={number}", path, f"new value ({enum.removeprefix('proto.')})", str(number), vehicle)
            for path, enum, number in _unknown_values(part, "")
            if number not in IGNORED_VALUES.get(enum.removeprefix("proto."), ())
        )
    return findings


class UnknownData:
    """The unknown data of all accounts since the start, and what the user has already dealt with."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._hass = hass
        self._store: Store[dict[str, list[str]]] = Store(hass, 1, f"{DOMAIN}.{UNKNOWN_DATA}")
        self._findings: dict[str, Finding] = {}
        self._handled: set[str] | None = None

    async def async_load(self) -> None:
        """Load what was reported or ignored before."""
        if self._handled is None:
            stored = await self._store.async_load()
            self._handled = set((stored or {}).get("handled", []))

    @property
    def pending(self) -> list[Finding]:
        """Return what the user has neither reported nor ignored."""
        return [finding for key, finding in self._findings.items() if key not in (self._handled or ())]

    @callback
    def async_add(self, findings: list[Finding]) -> None:
        """Add findings and raise the repair issue when there is something the user has not seen."""
        if not findings or self._handled is None:
            return
        before = len(self.pending)
        for finding in findings:
            known = self._findings.get(finding.key)
            # A field often arrives without a value first
            if known is None or len(finding.content) > len(known.content):
                self._findings[finding.key] = finding

        count = len(self.pending)
        if count and (count != before or not ir.async_get(self._hass).async_get_issue(DOMAIN, UNKNOWN_DATA)):
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                UNKNOWN_DATA,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=UNKNOWN_DATA,
                translation_placeholders={"count": str(count)},
            )

    @callback
    def async_forget(self, entry_id: str) -> None:
        """Drop the findings of an account when it is unloaded, for example to switch the option off.

        With the option on, the next status of the cars brings them back.
        """
        self._findings = {key: finding for key, finding in self._findings.items() if finding.entry_id != entry_id}
        if not self.pending:
            ir.async_delete_issue(self._hass, DOMAIN, UNKNOWN_DATA)

    async def async_mark_handled(self, keys: Iterable[str]) -> None:
        """Remember what was reported or ignored, so it does not come back."""
        self._handled = (self._handled or set()) | set(keys)
        await self._store.async_save({"handled": sorted(self._handled)})

    def report(self, versions: str, issue_tracker: str) -> Report:
        """Return the report of the pending findings, as many as fit into a link."""
        findings = self.pending
        while True:
            report = _build_report(findings, versions, issue_tracker)
            if len(report.url) <= MAX_URL_LENGTH or len(findings) <= 1:
                return report
            findings = findings[:-1]


def _build_report(findings: list[Finding], versions: str, issue_tracker: str) -> Report:
    data = "\n".join(
        [
            "| Field | What is new | Content |",
            "|---|---|---|",
            *(f"| {_cell(f.name)} | {f.kind} | {_cell(f.content)} |" for f in findings),
        ]
    )
    vehicle = "\n".join(f"- {line}" for line in (*dict.fromkeys(f.vehicle for f in findings), versions))
    names = [f"{f.name} = {f.content}" if f.kind.startswith("new value") else f.name for f in findings]
    title = f"{REPORT_TITLE}: " + ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    query = {"template": REPORT_TEMPLATE, "title": title, "vehicle": vehicle, "data": data}
    return Report(
        keys=frozenset(f.key for f in findings),
        data=data,
        vehicle=vehicle,
        url=f"{issue_tracker}/new?{urlencode(query, quote_via=quote)}",
    )


def existing_reports_url(issue_tracker: str) -> str:
    """Return the link to the reports other users have sent, open and closed."""
    return f"{issue_tracker}?{urlencode({'q': f'is:issue label:"{REPORT_LABEL}"'}, quote_via=quote)}"


_DATA_UNKNOWN_DATA: HassKey[UnknownData] = HassKey("mbapi2020_unknown_data")


@callback
def async_get_unknown_data(hass: HomeAssistant) -> UnknownData:
    """Return the unknown data, shared by all accounts."""
    if _DATA_UNKNOWN_DATA not in hass.data:
        hass.data[_DATA_UNKNOWN_DATA] = UnknownData(hass)
    return hass.data[_DATA_UNKNOWN_DATA]


@callback
def async_check_message(hass: HomeAssistant, client: Client, message: Any) -> None:
    """Look for unknown data in a message of the websocket, if the user wants to know."""
    if not client.config_entry.options.get(CONF_REPORT_UNKNOWN_DATA, False):
        return
    try:
        entry_id = client.config_entry.entry_id
        findings = [replace(finding, entry_id=entry_id) for finding in find_unknown_data(client, message)]
        async_get_unknown_data(hass).async_add(findings)
    except Exception as err:  # noqa: BLE001 - a report must never stop the processing of a message
        LOGGER.debug("Check for unknown data failed: %s", type(err).__name__)
