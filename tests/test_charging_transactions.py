"""The charging sessions of an account become a last-session sensor and two counters.

The payloads are built here in the shape the backend answers with - a monthly
list keyed by day, and a second list that names the VIN - from fabricated
values. What is pinned: which sessions are read and how, which car they go to,
and that a counter adds every session exactly once, across restarts and months.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from custom_components.mbapi2020.car import Car
from custom_components.mbapi2020.charging_transactions import (
    ChargingSession,
    ChargingTransactions,
    is_monthly_response,
    months_to_fetch,
    parse_sessions,
    parse_vin_index,
)
from custom_components.mbapi2020.const import (
    CHARGING_TRANSACTIONS_FAILURES_BEFORE_BACKOFF,
    CHARGING_TRANSACTIONS_RETRY_INTERVAL,
    CHARGING_TRANSACTIONS_UPDATE_INTERVAL,
)
from custom_components.mbapi2020.sensor import (
    CHARGING_COST_TOTAL,
    CHARGING_ENERGY_TOTAL,
    CHARGING_LAST_SESSION,
    MercedesMEChargingCounterSensor,
    MercedesMEChargingLastSessionSensor,
)

from .conftest import SYNTH_FIN, SYNTH_VIN

OTHER_VIN = "W1NKM5BB6VU000001"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _home(start: str, stop: str, kwh: float, price: float) -> dict[str, Any]:
    return {
        "chargingAmountInKwh": kwh,
        "currency": "GBP",
        "grossPrice": price,
        "location": {
            "address": "1 Synthetic Street",
            "city": "Synthtown",
            "countryCode": "GB",
            "name": "home",
            "postalCode": "SY1 1TH",
        },
        "savedCO2": {},
        "startDateTime": start,
        "stopDateTime": stop,
        "type": "PRIVATE_HOME",
    }


def _public(start: str, stop: str, kwh: float, price: float) -> dict[str, Any]:
    session = _home(start, stop, kwh, price)
    session["type"] = "PUBLIC"
    session["location"] = {
        "address": "Fuel Station 94 Example Rd",
        "city": "Exampleham",
        "countryCode": "GB",
        "name": "Exampleham",
        "postalCode": "EX1 2AM",
    }
    return session


def _month(transactions: dict[str, list[dict[str, Any]]] | None) -> dict[str, Any]:
    """Build a monthly list; None is a month without any session."""
    payload: dict[str, Any] = {
        "generalLegalTexts": {"legalTextGeneral": "text"},
        "private": {},
        "privateHome": {},
        "privateVbr": {},
        "public": {"currency": "GBP", "sumOfSavedCO2": {}},
        "registrationDate": "2026-07-19",
        "total": {"currency": "GBP"},
    }
    if transactions is not None:
        payload["transactions"] = transactions
    return payload


NOVEMBER = _month(
    {
        # Listed under the day it ended, and deliberately not in order
        "2026-11-30": [
            _home("2026-11-29T23:05:00.000Z", "2026-11-30T07:49:00.000Z", 47.5, 3.3299999237060547),
        ],
        "2026-11-19": [
            _public("2026-11-19T18:51:28.000Z", "2026-11-19T18:57:28.000Z", 12.123000144958496, 7.150000095367432),
        ],
    }
)
DECEMBER = _month(
    {
        "2026-12-04": [
            _home("2026-12-03T23:06:00.000Z", "2026-12-04T10:11:00.000Z", 27.700000762939453, 1.940000057220459),
        ],
    }
)


def _user_transaction(start: str, stop: str, vin: str) -> dict[str, Any]:
    return {
        "amount": "27.70 kWh",
        "endTime": stop,
        "provider": "home",
        "startTime": start,
        "totalCost": "£1.94",
        "transactionCategory": "CHARGING",
        "vin": vin,
    }


class FakeWebApi:
    """Answer the two requests from prepared payloads and count the calls."""

    def __init__(self, months: dict[tuple[int, int], Any], user_transactions: Any = None) -> None:
        """Store the payloads."""
        self.months = months
        self.user_transactions = user_transactions
        self.month_calls: list[tuple[int, int]] = []
        self.user_calls = 0

    async def get_charging_transactions(self, year: int, month: int) -> Any:
        """Return the monthly list."""
        self.month_calls.append((year, month))
        return self.months.get((year, month))

    async def get_user_transactions(self) -> Any:
        """Return the list that names the VIN."""
        self.user_calls += 1
        return self.user_transactions


def _client(webapi: FakeWebApi, vins: tuple[str, ...] = (SYNTH_VIN,), excluded: list[str] | None = None):
    return SimpleNamespace(webapi=webapi, cars={vin: Car(vin) for vin in vins}, excluded_cars=excluded or [])


def _store(webapi: FakeWebApi, **kwargs) -> ChargingTransactions:
    return ChargingTransactions(_client(webapi, **kwargs))


# --- reading the lists -------------------------------------------------


def test_sessions_are_read_oldest_first_with_the_float_noise_rounded_away() -> None:
    """The values are single precision floats on the wire."""
    sessions = parse_sessions(NOVEMBER)

    assert [session.session_type for session in sessions] == ["PUBLIC", "PRIVATE_HOME"]
    assert sessions[0].energy_kwh == 12.123
    assert sessions[0].cost == 7.15
    assert sessions[1].cost == 3.33
    assert sessions[1].stop == datetime(2026, 11, 30, 7, 49, tzinfo=UTC)


def test_the_home_address_is_dropped_and_a_public_charger_keeps_its_own() -> None:
    """The owner's address must not reach a state attribute."""
    public, home = parse_sessions(NOVEMBER)

    assert (home.location_name, home.location_address, home.location_city) == ("home", None, None)
    assert public.location_address == "Fuel Station 94 Example Rd"
    assert public.location_city == "Exampleham"


def test_a_month_without_sessions_is_a_valid_answer_with_nothing_in_it() -> None:
    """Such a month has no transactions key at all, which is not an error."""
    assert is_monthly_response(_month(None))
    assert parse_sessions(_month(None)) == []


def test_an_error_body_or_no_answer_is_not_taken_for_a_month() -> None:
    """The REST wrapper returns the error JSON, an empty list or None."""
    assert not is_monthly_response({"code": "404", "errors": []})
    assert not is_monthly_response([])
    assert not is_monthly_response(None)


def test_a_malformed_session_is_skipped_without_losing_the_others() -> None:
    """One broken entry must not cost the rest of the month."""
    payload = _month(
        {
            "2026-12-04": [
                {"chargingAmountInKwh": 5.0, "startDateTime": "not a time", "stopDateTime": "2026-12-04T10:11:00Z"},
                {"startDateTime": "2026-12-03T23:06:00Z", "stopDateTime": "2026-12-04T10:11:00Z"},
                "unexpected",
                _home("2026-12-03T23:06:00.000Z", "2026-12-04T10:11:00.000Z", 27.7, 1.94),
            ],
            "2026-12-05": "unexpected",
        }
    )

    assert [session.energy_kwh for session in parse_sessions(payload)] == [27.7]


def test_january_asks_for_december_of_the_year_before() -> None:
    """The previous month is read as well, across the turn of the year."""
    assert months_to_fetch(datetime(2027, 1, 1, 0, 30, tzinfo=UTC)) == [(2026, 12), (2027, 1)]
    assert months_to_fetch(datetime(2026, 3, 31, 23, 0, tzinfo=UTC)) == [(2026, 2), (2026, 3)]


def test_the_vin_list_is_keyed_by_start_and_end_cut_to_the_minute() -> None:
    """One list carries seconds and the other does not."""
    index = parse_vin_index(
        {"transactions": [_user_transaction("2026-11-19T18:51:00Z", "2026-11-19T18:57:00Z", SYNTH_VIN)]}
    )
    public = parse_sessions(NOVEMBER)[0]

    assert index == {(public.start.replace(second=0), public.stop.replace(second=0)): SYNTH_VIN}
    assert parse_vin_index(None) == {}
    assert parse_vin_index({"transactions": [{"vin": SYNTH_VIN}]}) == {}


# --- assigning sessions to cars ----------------------------------------


def test_one_car_gets_every_session_without_asking_the_second_list() -> None:
    """With a single car there is nothing to match."""
    webapi = FakeWebApi({(2026, 11): NOVEMBER, (2026, 12): DECEMBER})
    store = _store(webapi)

    assert asyncio.run(store.async_update(NOW)) is True

    assert webapi.month_calls == [(2026, 11), (2026, 12)]
    assert webapi.user_calls == 0
    sessions = store.sessions_for(SYNTH_VIN)
    assert [session.energy_kwh for session in sessions] == [12.123, 47.5, 27.7]
    assert {session.vin for session in sessions} == {SYNTH_VIN}


def test_the_list_is_read_once_per_interval() -> None:
    """The coordinator asks every three minutes, the backend is asked hourly."""
    webapi = FakeWebApi({(2026, 11): NOVEMBER, (2026, 12): DECEMBER})
    store = _store(webapi)

    asyncio.run(store.async_update(NOW))
    assert asyncio.run(store.async_update(NOW + timedelta(minutes=3))) is False
    assert len(webapi.month_calls) == 2

    assert asyncio.run(store.async_update(NOW + CHARGING_TRANSACTIONS_UPDATE_INTERVAL)) is True
    assert len(webapi.month_calls) == 4


def test_an_account_without_the_list_is_asked_once_a_day_after_a_few_attempts() -> None:
    """A region or account that does not offer it should not be asked every hour."""
    webapi = FakeWebApi({})
    store = _store(webapi)

    now = NOW
    for _ in range(CHARGING_TRANSACTIONS_FAILURES_BEFORE_BACKOFF):
        assert asyncio.run(store.async_update(now)) is False
        now += CHARGING_TRANSACTIONS_UPDATE_INTERVAL
    calls = len(webapi.month_calls)

    asyncio.run(store.async_update(now))
    assert len(webapi.month_calls) == calls

    asyncio.run(store.async_update(now + CHARGING_TRANSACTIONS_RETRY_INTERVAL))
    assert len(webapi.month_calls) == calls + 2


def test_a_failed_read_keeps_the_sessions_that_were_known() -> None:
    """The sensors must not lose their data over one bad answer."""
    webapi = FakeWebApi({(2026, 11): NOVEMBER, (2026, 12): DECEMBER})
    store = _store(webapi)
    asyncio.run(store.async_update(NOW))

    webapi.months = {}
    asyncio.run(store.async_update(NOW + CHARGING_TRANSACTIONS_UPDATE_INTERVAL))

    assert len(store.sessions_for(SYNTH_VIN)) == 3


def test_with_two_cars_a_session_goes_to_the_car_the_second_list_names() -> None:
    """Start and end time are the only thing the two lists share."""
    webapi = FakeWebApi(
        {(2026, 11): NOVEMBER, (2026, 12): DECEMBER},
        {
            "transactions": [
                _user_transaction("2026-12-03T23:06:00Z", "2026-12-04T10:11:00Z", OTHER_VIN),
                _user_transaction("2026-11-29T23:05:00Z", "2026-11-30T07:49:00Z", SYNTH_VIN),
            ]
        },
    )
    store = _store(webapi, vins=(SYNTH_VIN, OTHER_VIN))

    asyncio.run(store.async_update(NOW))

    assert webapi.user_calls == 1
    assert [session.energy_kwh for session in store.sessions_for(SYNTH_VIN)] == [47.5]
    assert [session.energy_kwh for session in store.sessions_for(OTHER_VIN)] == [27.7]


def test_a_session_nobody_names_is_left_out_instead_of_guessed() -> None:
    """The public session is in neither entry of the second list."""
    webapi = FakeWebApi(
        {(2026, 11): NOVEMBER, (2026, 12): _month(None)},
        {"transactions": [_user_transaction("2026-11-29T23:05:00Z", "2026-11-30T07:49:00Z", SYNTH_VIN)]},
    )
    store = _store(webapi, vins=(SYNTH_VIN, OTHER_VIN))

    asyncio.run(store.async_update(NOW))

    assert [session.session_type for session in store.sessions_for(SYNTH_VIN)] == ["PRIVATE_HOME"]
    assert not store.has_sessions(OTHER_VIN)


def test_an_excluded_car_also_means_the_sessions_have_to_be_matched() -> None:
    """One car in Home Assistant is not one car in the account."""
    webapi = FakeWebApi({(2026, 11): _month(None), (2026, 12): DECEMBER}, {"transactions": []})
    store = _store(webapi, excluded=[OTHER_VIN])

    asyncio.run(store.async_update(NOW))

    assert webapi.user_calls == 1
    assert not store.has_sessions(SYNTH_VIN)


def test_the_second_list_may_name_the_car_by_its_fin() -> None:
    """A car is stored under one identifier and may be reported under the other."""
    webapi = FakeWebApi(
        {(2026, 11): _month(None), (2026, 12): DECEMBER},
        {"transactions": [_user_transaction("2026-12-03T23:06:00Z", "2026-12-04T10:11:00Z", SYNTH_FIN.lower())]},
    )
    client = _client(webapi, vins=(SYNTH_VIN, OTHER_VIN))
    client.cars[SYNTH_VIN].masterdata = {"fin": SYNTH_FIN, "vin": SYNTH_VIN}
    store = ChargingTransactions(client)

    asyncio.run(store.async_update(NOW))

    assert [session.energy_kwh for session in store.sessions_for(SYNTH_VIN)] == [27.7]


# --- the sensors -------------------------------------------------------


class FakeSessions:
    """Stand-in for the store: the sessions of one car, replaceable per test."""

    def __init__(self) -> None:
        """Start without sessions."""
        self.sessions: list[ChargingSession] = []
        self.loaded = True

    def sessions_for(self, vin: str) -> list[ChargingSession]:
        """Return the sessions."""
        return self.sessions


def _session(stop: datetime, kwh: float = 10.0, cost: float | None = 1.0, currency: str | None = "GBP"):
    return ChargingSession(
        start=stop - timedelta(hours=8),
        stop=stop,
        energy_kwh=kwh,
        cost=cost,
        currency=currency,
        session_type="PRIVATE_HOME",
        location_name="home",
        vin=SYNTH_VIN,
    )


def _sensor(sensor_class, description, sessions: FakeSessions):
    client = SimpleNamespace(cars={SYNTH_VIN: Car(SYNTH_VIN)}, charging_transactions=sessions)
    coordinator = SimpleNamespace(hass=None, client=client, config_entry=SimpleNamespace(options={}))
    return sensor_class(description, SYNTH_VIN, coordinator)


DAY_1 = datetime(2026, 11, 30, 7, 49, tzinfo=UTC)
DAY_2 = datetime(2026, 12, 4, 10, 11, tzinfo=UTC)
DAY_3 = datetime(2027, 1, 2, 6, 0, tzinfo=UTC)


def test_the_last_session_sensor_shows_the_end_and_carries_the_details() -> None:
    """The state is a timestamp, everything else an attribute."""
    sessions = FakeSessions()
    sensor = _sensor(MercedesMEChargingLastSessionSensor, CHARGING_LAST_SESSION, sessions)
    assert sensor.native_value is None

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=27.7, cost=1.94)]
    assert sensor._refresh() is True
    assert sensor._refresh() is False

    assert sensor.native_value == DAY_2
    attributes = sensor.extra_state_attributes
    assert attributes["energy"] == 27.7
    assert attributes["cost"] == 1.94
    assert attributes["currency"] == "GBP"
    assert attributes["type"] == "PRIVATE_HOME"
    assert "address" not in attributes


def test_the_last_session_stays_when_its_month_is_no_longer_read() -> None:
    """Two months without charging must not turn the sensor to unknown."""
    sessions = FakeSessions()
    sensor = _sensor(MercedesMEChargingLastSessionSensor, CHARGING_LAST_SESSION, sessions)
    sessions.sessions = [_session(DAY_1)]
    sensor._refresh()

    sessions.sessions = []
    sensor._refresh()
    assert sensor.native_value == DAY_1


def test_the_listed_sessions_are_an_attribute_with_the_fields_of_the_last_one() -> None:
    """Each entry carries the same names as the last session."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1, kwh=20.0, cost=2.0), _session(DAY_2, kwh=47.3, cost=3.31)]
    sensor = _sensor(MercedesMEChargingLastSessionSensor, CHARGING_LAST_SESSION, sessions)
    sensor._refresh()

    listed = sensor.extra_state_attributes["sessions"]

    assert [entry["end"] for entry in listed] == [DAY_1, DAY_2]
    assert listed[1] == {
        "start": DAY_2 - timedelta(hours=8),
        "end": DAY_2,
        "energy": 47.3,
        "energy_unit": "kWh",
        "cost": 3.31,
        "currency": "GBP",
        "type": "PRIVATE_HOME",
        "location": "home",
    }


def test_a_session_listed_late_behind_the_last_one_changes_the_sensor() -> None:
    """The end of the last session stays the same; the list is what has to be written."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_2)]
    sensor = _sensor(MercedesMEChargingLastSessionSensor, CHARGING_LAST_SESSION, sessions)
    assert sensor._refresh() is True
    assert sensor._refresh() is False

    sessions.sessions = [_session(DAY_1, cost=5.0), _session(DAY_2)]

    assert sensor._refresh() is True
    assert sensor.native_value == DAY_2
    assert [entry["end"] for entry in sensor.extra_state_attributes["sessions"]] == [DAY_1, DAY_2]


def test_a_price_filled_in_on_an_older_session_changes_the_sensor() -> None:
    """A change anywhere in the list has to reach whoever reads it."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1, cost=None), _session(DAY_2)]
    sensor = _sensor(MercedesMEChargingLastSessionSensor, CHARGING_LAST_SESSION, sessions)
    sensor._refresh()
    assert "cost" not in sensor.extra_state_attributes["sessions"][0]

    sessions.sessions = [_session(DAY_1, cost=4.2), _session(DAY_2)]

    assert sensor._refresh() is True
    assert sensor.extra_state_attributes["sessions"][0]["cost"] == 4.2


def test_the_list_is_empty_when_nothing_is_listed_and_kept_out_of_the_recorder() -> None:
    """The last session stays, the list shows what is listed now."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1)]
    sensor = _sensor(MercedesMEChargingLastSessionSensor, CHARGING_LAST_SESSION, sessions)
    sensor._refresh()

    sessions.sessions = []
    sensor._refresh()

    assert sensor.extra_state_attributes["sessions"] == []
    assert sensor.extra_state_attributes["end"] == DAY_1
    assert "sessions" in MercedesMEChargingLastSessionSensor._unrecorded_attributes


def test_a_counter_starts_at_zero_behind_the_sessions_that_already_exist() -> None:
    """Sessions from before the sensor existed are not counted."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1), _session(DAY_2)]
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)

    sensor._refresh()

    assert sensor.native_value == 0
    assert sensor.extra_state_attributes["last_session_end"] == DAY_2


def test_a_counter_adds_each_new_session_exactly_once() -> None:
    """The same list is seen again every few minutes."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1)]
    energy = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    cost = _sensor(MercedesMEChargingCounterSensor, CHARGING_COST_TOTAL, sessions)
    energy._refresh()
    cost._refresh()

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=27.7, cost=1.94)]
    assert energy._refresh() is True
    assert energy._refresh() is False
    cost._refresh()
    cost._refresh()

    assert energy.native_value == 27.7
    assert cost.native_value == 1.94
    assert cost.native_unit_of_measurement == "GBP"
    assert energy.native_unit_of_measurement == "kWh"


def test_a_counter_keeps_counting_when_the_older_months_drop_out_of_the_list() -> None:
    """Only two months are read, so earlier sessions disappear over time."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1)]
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    sensor._refresh()

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=27.7)]
    sensor._refresh()
    sessions.sessions = [_session(DAY_2, kwh=27.7), _session(DAY_3, kwh=40.1)]
    sensor._refresh()
    sessions.sessions = []
    sensor._refresh()

    assert sensor.native_value == 67.8


def test_a_restored_counter_continues_where_it_stopped() -> None:
    """A restart must neither lose the total nor count a session twice."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=27.7, cost=1.94)]
    before = _sensor(MercedesMEChargingCounterSensor, CHARGING_COST_TOTAL, sessions)
    before._restore({"total": 10.0, "last_session_end": DAY_1.isoformat(), "native_unit_of_measurement": "GBP"})
    before._refresh()
    stored = before.extra_restore_state_data.as_dict()
    assert stored["total"] == 11.94
    assert stored["last_session_end"] == DAY_2.isoformat()
    assert stored["native_unit_of_measurement"] == "GBP"
    assert sorted(stored["counted"].values(), key=str) == [1.94, None]

    after = _sensor(MercedesMEChargingCounterSensor, CHARGING_COST_TOTAL, sessions)
    after._restore(stored)
    after._refresh()

    assert after.native_value == 11.94
    assert after.native_unit_of_measurement == "GBP"


def test_a_session_in_another_currency_is_not_added_to_the_cost() -> None:
    """One total has one currency."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1)]
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_COST_TOTAL, sessions)
    sensor._refresh()

    sessions.sessions = [_session(DAY_1), _session(DAY_2, cost=2.5, currency="EUR")]
    sensor._refresh()

    assert sensor.native_value == 0
    assert sensor.native_unit_of_measurement == "GBP"


def test_a_session_listed_late_behind_a_newer_one_is_still_counted() -> None:
    """A public charge may reach the list after the home charge that followed it."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1)]
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    sensor._refresh()

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=27.7)]
    sensor._refresh()
    late = _session(DAY_2 - timedelta(days=1), kwh=12.1)
    sessions.sessions = [_session(DAY_1), late, _session(DAY_2, kwh=27.7)]
    assert sensor._refresh() is True
    assert sensor._refresh() is False

    assert sensor.native_value == 39.8
    assert sensor.extra_state_attributes["last_session_end"] == DAY_2


def test_a_price_filled_in_later_is_added_when_it_arrives() -> None:
    """The energy is counted at once, the cost as soon as there is one."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1)]
    energy = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    cost = _sensor(MercedesMEChargingCounterSensor, CHARGING_COST_TOTAL, sessions)
    energy._refresh()
    cost._refresh()

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=27.7, cost=None)]
    energy._refresh()
    cost._refresh()
    assert (energy.native_value, cost.native_value) == (27.7, 0)

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=27.7, cost=1.94)]
    energy._refresh()
    assert cost._refresh() is True
    cost._refresh()

    assert (energy.native_value, cost.native_value) == (27.7, 1.94)


def test_a_corrected_session_changes_the_total_by_the_difference() -> None:
    """Neither added a second time nor left at the old value."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1)]
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    sensor._refresh()

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=27.7)]
    sensor._refresh()
    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=25.2)]
    sensor._refresh()

    assert sensor.native_value == 25.2


def test_a_session_from_before_the_counter_is_never_counted_even_when_it_changes() -> None:
    """The counter starts at zero and that start must hold."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1, cost=None)]
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_COST_TOTAL, sessions)
    sensor._refresh()

    sessions.sessions = [_session(DAY_1, cost=3.33)]
    sensor._refresh()

    assert sensor.native_value == 0


def test_a_counter_stored_by_the_first_version_is_taken_over_without_recounting() -> None:
    """That version kept the end of the last counted session and no list."""
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=47.3)]
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    sensor._restore({"total": 47.3, "last_session_end": DAY_2.isoformat(), "native_unit_of_measurement": "kWh"})
    sensor._refresh()
    assert sensor.native_value == 47.3

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=47.3), _session(DAY_3, kwh=10.0)]
    sensor._refresh()
    sensor._refresh()

    assert sensor.native_value == 57.3


def test_a_first_version_counter_is_not_recounted_when_the_list_arrives_after_the_first_update() -> None:
    """The sensor is updated once before the list is read; that empty list must not end the takeover."""
    sessions = FakeSessions()
    sessions.loaded = False
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    sensor._restore({"total": 47.3, "last_session_end": DAY_2.isoformat(), "native_unit_of_measurement": "kWh"})
    sensor._refresh()
    assert sensor.native_value == 47.3

    sessions.loaded = True
    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=47.3)]
    sensor._refresh()
    assert sensor.native_value == 47.3

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=47.3), _session(DAY_3, kwh=10.0)]
    sensor._refresh()

    assert sensor.native_value == 57.3


def test_a_counter_without_a_stored_state_does_not_start_before_the_list_is_read() -> None:
    """A sensor known to the registry is created before the list; it must still start behind the listed sessions."""
    sessions = FakeSessions()
    sessions.loaded = False
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    sensor._refresh()

    sessions.loaded = True
    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=47.3)]
    sensor._refresh()
    assert sensor.native_value == 0

    sessions.sessions = [_session(DAY_1), _session(DAY_2, kwh=47.3), _session(DAY_3, kwh=10.0)]
    sensor._refresh()

    assert sensor.native_value == 10.0


def test_the_store_reports_the_list_as_read_only_after_a_valid_answer() -> None:
    """A failed read leaves the store unread, a valid one marks it for good."""
    webapi = FakeWebApi({})
    store = _store(webapi)
    asyncio.run(store.async_update(NOW))
    assert store.loaded is False

    webapi.months = {(2026, 11): NOVEMBER, (2026, 12): DECEMBER}
    asyncio.run(store.async_update(NOW + CHARGING_TRANSACTIONS_UPDATE_INTERVAL))
    assert store.loaded is True

    webapi.months = {}
    asyncio.run(store.async_update(NOW + 2 * CHARGING_TRANSACTIONS_UPDATE_INTERVAL))
    assert store.loaded is True


def test_sessions_that_can_no_longer_be_listed_are_forgotten() -> None:
    """The stored list must not grow for as long as the car is charged."""
    sessions = FakeSessions()
    sensor = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    sensor._restore({"total": 0, "counted": {}, "last_session_end": None, "native_unit_of_measurement": "kWh"})

    for week in range(30):
        sessions.sessions = [_session(DAY_1 + timedelta(weeks=week), kwh=10.0)]
        sensor._refresh()

    assert sensor.native_value == 300
    assert len(sensor.extra_restore_state_data.as_dict()["counted"]) <= 11


def test_the_unit_comes_from_the_sensor_platform(monkeypatch) -> None:
    """The entity base class answers None for a described entity."""
    # Only resolvable once the entity is added to a platform, which no test here does
    monkeypatch.setattr(MercedesMEChargingCounterSensor, "_unit_of_measurement_translation_key", None)
    sessions = FakeSessions()
    sessions.sessions = [_session(DAY_1)]
    energy = _sensor(MercedesMEChargingCounterSensor, CHARGING_ENERGY_TOTAL, sessions)
    cost = _sensor(MercedesMEChargingCounterSensor, CHARGING_COST_TOTAL, sessions)
    cost._refresh()

    assert energy.unit_of_measurement == "kWh"
    assert cost.unit_of_measurement == "GBP"
