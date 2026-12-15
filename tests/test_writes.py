"""Every write is read back and reported on the event bus, whatever happened.

A person tapping a control sees the error; an automation or a schedule does
not, so the outcome has to be an event someone else can listen for. These run
on the fake unit, which enforces the register rules, and bend it per test to
make a write that is lost, refused, ignored or half-kept.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pymodbus.exceptions import ModbusIOException
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.jablotron_futura_modbus.const import DOMAIN, EVENT_WRITTEN
from custom_components.jablotron_futura_modbus.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.jablotron_futura_modbus.registers import BY_KEY, Table

from tests.conftest import ModbusExceptionResponse, ModbusOkResponse

FIELDS = {"entry_id", "at", "key", "table", "address", "old", "new",
          "read_back", "applied", "outcome"}


@pytest.fixture
def coordinator(hass: HomeAssistant, setup_integration):
    return hass.data[DOMAIN][setup_integration.entry_id]


@pytest.fixture
def events(hass: HomeAssistant):
    return async_capture_events(hass, EVENT_WRITTEN)


def _ignore_writes(fake, *, to: set[int] | None = None) -> None:
    """The unit acknowledges a write and keeps the register as it was."""
    original = fake.write_register

    async def write_register(address, value=0, **kwargs):
        if to is None or address in to:
            return ModbusOkResponse([])
        return await original(address, value=value, **kwargs)

    fake.write_register = write_register


def _keep_different(fake, offset: int) -> None:
    """The unit keeps the value, but `offset` away from what was written."""
    original = fake.write_register

    async def write_register(address, value=0, **kwargs):
        return await original(address, value=value + offset, **kwargs)

    fake.write_register = write_register


def _silent_write(fake) -> None:
    async def write_register(address, value=0, **kwargs):
        raise ModbusIOException("No response received")

    fake.write_register = write_register


async def test_a_write_taken_is_applied(coordinator, events, hass):
    before = coordinator.data.get("ventilation")
    new = 3 if before != 3 else 4
    await coordinator.async_write("ventilation", new)
    await hass.async_block_till_done()

    (event,) = events
    assert set(event.data) == FIELDS
    assert event.data["entry_id"] == coordinator.config_entry.entry_id
    assert (event.data["key"], event.data["table"], event.data["address"]) == (
        "ventilation", "holding", 0)
    assert (event.data["old"], event.data["new"], event.data["read_back"]) == (
        before, new, new)
    assert event.data["outcome"] == "applied"
    assert event.data["applied"] is True
    assert list(coordinator.write_log) == [
        {k: v for k, v in event.data.items() if k != "entry_id"}]


async def test_a_write_not_applied(coordinator, events, mock_client):
    _ignore_writes(mock_client)
    old = mock_client.peek(Table.HOLDING, 0)
    new = 3 if old != 3 else 4

    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_write("ventilation", new)

    assert raised.value.translation_key == "write_not_applied"
    (event,) = events
    assert event.data["outcome"] == "not_applied"
    assert event.data["applied"] is False
    assert (event.data["old"], event.data["new"], event.data["read_back"]) == (
        old, new, old)


@pytest.mark.parametrize("fails", ["timeout", "connection"])
async def test_a_write_with_no_answer(coordinator, events, mock_client, fails):
    if fails == "timeout":
        _silent_write(mock_client)
    else:
        async def lost(address, value=0, **kwargs):
            raise ConnectionError("reset")
        mock_client.write_register = lost

    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_write("ventilation", 3)

    assert raised.value.translation_key == "write_failed"
    (event,) = events
    assert event.data["outcome"] == "no_answer"
    assert event.data["applied"] is False
    assert event.data["read_back"] is None
    assert event.data["new"] == 3


async def test_a_refused_write_is_refused(coordinator, events, mock_client):
    async def refuse(address, value=0, **kwargs):
        return ModbusExceptionResponse(2)

    mock_client.write_register = refuse

    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_write("ventilation", 3)

    assert raised.value.translation_key == "write_refused"
    (event,) = events
    assert event.data["outcome"] == "refused"
    assert event.data["applied"] is False
    assert event.data["read_back"] is None


async def test_a_write_that_landed_but_was_not_read_back(
    coordinator, events, mock_client
):
    """Acknowledged, then the read-back timed out: never `applied`, never lost."""
    old = mock_client.peek(Table.HOLDING, 0)
    original = mock_client.write_register

    async def write_then_go_quiet(address, value=0, **kwargs):
        result = await original(address, value=value, **kwargs)
        mock_client.silent = lambda *_: True
        return result

    mock_client.write_register = write_then_go_quiet
    new = 3 if old != 3 else 4

    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_write("ventilation", new)

    assert raised.value.translation_key == "write_failed"
    (event,) = events
    assert event.data["outcome"] == "no_answer"
    assert event.data["old"] == old
    assert event.data["new"] == new
    assert event.data["read_back"] is None


async def test_a_countdown_read_back_a_little_lower_is_applied(
    coordinator, events, mock_client
):
    original = mock_client.write_register
    kept = {"offset": -3}

    async def write_register(address, value=0, **kwargs):
        return await original(address, value=value + kept["offset"], **kwargs)

    mock_client.write_register = write_register

    await coordinator.async_write("boost_timer", 600)
    assert events[-1].data["outcome"] == "applied"
    assert (events[-1].data["new"], events[-1].data["read_back"]) == (600, 597)

    kept["offset"] = -6
    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_write("boost_timer", 600)
    assert raised.value.translation_key == "write_not_applied"
    assert events[-1].data["outcome"] == "not_applied"
    assert events[-1].data["read_back"] == 594

    kept["offset"] = 0
    await coordinator.async_write("boost_timer", 0)
    assert events[-1].data["outcome"] == "applied"
    assert events[-1].data["read_back"] == 0


async def test_a_countdown_cannot_read_back_above_what_was_written(
    coordinator, events, mock_client
):
    _keep_different(mock_client, +1)
    with pytest.raises(HomeAssistantError):
        await coordinator.async_write("boost_timer", 600)
    assert events[-1].data["outcome"] == "not_applied"


async def test_a_scaled_value_compares_raw_words(coordinator, events, mock_client):
    reg = BY_KEY["temperature_setpoint"]
    await coordinator.async_write("temperature_setpoint", 21.5)

    (event,) = events
    assert event.data["outcome"] == "applied"
    assert event.data["new"] == event.data["read_back"] == 21.5
    assert mock_client.peek(Table.HOLDING, reg.address) == round(21.5 / reg.scale)


async def test_a_value_the_unit_changes_is_not_applied(
    coordinator, events, mock_client
):
    """No float tolerance: one raw step away is a different value."""
    _keep_different(mock_client, +1)
    with pytest.raises(HomeAssistantError):
        await coordinator.async_write("temperature_setpoint", 21.5)
    assert events[-1].data["outcome"] == "not_applied"


async def test_stop_all_reports_each_register(coordinator, events, mock_client):
    await coordinator.async_stop_all_functions()
    assert [e.data["key"] for e in events] == [
        "boost_timer", "circulation_timer", "overpressure_timer",
        "night_timer", "party_timer"]
    assert {e.data["outcome"] for e in events} == {"applied"}
    assert [e.data["address"] for e in events] == [1, 2, 3, 4, 5]

    events.clear()
    original = mock_client.write_registers

    async def one_comes_back(address, values=(), **kwargs):
        result = await original(address, values=values, **kwargs)
        mock_client.poke(Table.HOLDING, 3, 600)
        return result

    mock_client.write_registers = one_comes_back
    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_stop_all_functions()

    assert raised.value.translation_key == "write_not_applied"
    outcomes = {e.data["key"]: e.data["outcome"] for e in events}
    assert outcomes.pop("overpressure_timer") == "not_applied"
    assert set(outcomes.values()) == {"applied"}
    assert len(events) == 5


async def test_stop_all_with_no_answer_reports_every_register(
    coordinator, events, mock_client
):
    async def silent(address, values=(), **kwargs):
        raise ModbusIOException("No response received")

    mock_client.write_registers = silent
    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_stop_all_functions()
    assert raised.value.translation_key == "write_failed"
    assert [e.data["outcome"] for e in events] == ["no_answer"] * 5


async def test_a_raw_write_is_keyed_by_address(coordinator, events, mock_client):
    mock_client._store[Table.HOLDING][1234] = 0
    await coordinator.async_write_raw("holding", 1234, 5)

    (event,) = events
    assert event.data["key"] == "holding_1234"
    assert (event.data["address"], event.data["new"]) == (1234, 5)
    assert event.data["outcome"] == "applied"


async def test_a_raw_write_to_a_modelled_address_uses_its_key(
    coordinator, events, mock_client
):
    await coordinator.async_write_raw("holding", 1, 120)
    assert events[-1].data["key"] == "boost_timer"


async def test_a_raw_write_to_nowhere_is_refused(coordinator, events):
    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_write_raw("holding", 1234, 5)
    assert raised.value.translation_key == "write_refused"
    assert events[-1].data["outcome"] == "refused"


async def test_a_lost_connection_before_the_write_sends_nothing(
    coordinator, events, mock_client
):
    """The read before the write lost the connection: nothing is sent, and it is said."""
    async def lost(address, count=1, **kwargs):
        raise ConnectionError("reset")

    mock_client.read_holding_registers = lost
    with pytest.raises(HomeAssistantError) as raised:
        await coordinator.async_write("ventilation", 3)
    assert raised.value.translation_key == "write_failed"
    (event,) = events
    assert event.data["outcome"] == "no_answer"
    assert event.data["old"] is None
    assert mock_client.writes == []


async def test_a_timeout_before_the_write_does_not_stop_it(
    coordinator, events, mock_client
):
    """One unanswered read-before proceeds with the write, `old` unknown."""
    real = mock_client.read_holding_registers
    calls = 0

    async def first_unanswered(address, count=1, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ModbusIOException("No response received")
        return await real(address, count=count, **kwargs)

    mock_client.read_holding_registers = first_unanswered
    old = mock_client.peek(Table.HOLDING, 0)
    new = 3 if old != 3 else 4
    await coordinator.async_write("ventilation", new)
    (event,) = events
    assert event.data["outcome"] == "applied"
    assert event.data["old"] is None
    assert event.data["new"] == new


async def test_overlapping_writes_to_one_register_are_both_applied(
    hass, coordinator, events, mock_client
):
    """Each write's read-before, send and read-back run uninterrupted."""
    for name in ("read_holding_registers", "write_register"):
        real = getattr(mock_client, name)

        async def slow(*args, _real=real, **kwargs):
            await asyncio.sleep(0.01)  # a request on the wire takes time
            return await _real(*args, **kwargs)

        setattr(mock_client, name, slow)

    results = await asyncio.gather(
        coordinator.async_write("temperature_setpoint", 21.5),
        coordinator.async_write("temperature_setpoint", 22.0),
        return_exceptions=True,
    )
    await hass.async_block_till_done()

    assert results == [None, None]
    assert [(e.data["new"], e.data["read_back"], e.data["outcome"]) for e in events] == [
        (21.5, 21.5, "applied"),
        (22.0, 22.0, "applied"),
    ]


async def test_a_service_calls_context_reaches_the_event(
    hass, coordinator, events
):
    context = Context()
    await hass.services.async_call(
        DOMAIN, "set_function", {"function": "boost", "duration": 600},
        blocking=True, context=context,
    )
    await hass.async_block_till_done()
    assert events
    assert all(event.context.id == context.id for event in events)


async def test_secrets_never_leave_the_integration(
    hass: HomeAssistant, setup_integration, coordinator, events, mock_client
):
    # The fake keeps what it is given, as a unit might, and a slow poll then
    # reads the registers back into the coordinator before diagnostics run.
    secrets = {"access_code": 48271, "user_password": 31907,
               "password_timeout": 52613}

    for key, value in secrets.items():
        await coordinator.async_write(key, value)
    await hass.services.async_call(
        DOMAIN, "unlock_service", {"code": 40729}, blocking=True)
    coordinator._last_slow = 0.0
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert mock_client.peek(Table.HOLDING, 922) == 52613  # it did keep it

    assert [e.data["key"] for e in events] == [
        "access_code", "user_password", "password_timeout", "access_code"]
    for event in events:
        assert event.data["outcome"] == "applied"
        assert event.data["applied"] is True
        assert event.data["old"] is None
        assert event.data["new"] is None
        assert event.data["read_back"] is None

    where = json.dumps(
        {
            "events": [dict(e.data) for e in events],
            "write_log": list(coordinator.write_log),
            "diagnostics": await async_get_config_entry_diagnostics(
                hass, setup_integration),
        },
        default=str,
    )
    for value in (*secrets.values(), 40729):
        assert str(value) not in where


async def test_a_secret_is_applied_on_the_acknowledgment_alone(
    coordinator, events, mock_client
):
    """A code register is not compared with a read-back: it need not hold the code."""
    mock_client.poke(Table.HOLDING, 900, 7)
    _ignore_writes(mock_client, to={900})
    await coordinator.async_write("access_code", 123)
    assert events[-1].data["outcome"] == "applied"


async def test_a_refused_unlock_still_raises_its_own_error(
    hass: HomeAssistant, setup_integration, events, mock_client
):
    async def refuse(address, value=0, **kwargs):
        return ModbusExceptionResponse(2)

    mock_client.write_register = refuse

    with pytest.raises(ServiceValidationError, match="refused the service code"):
        await hass.services.async_call(
            DOMAIN, "unlock_service", {"code": 40729}, blocking=True)

    (event,) = events
    assert event.data["outcome"] == "refused"
    assert event.data["new"] is None


async def test_the_write_log_keeps_twenty(coordinator, mock_client):
    for value in range(25):
        await coordinator.async_write("ventilation", value % 6)
    assert len(coordinator.write_log) == 20


async def test_last_successful_read_moves_on_every_good_poll(
    hass: HomeAssistant, coordinator, mock_client, freezer
):
    entity = "sensor.jablotron_futura_last_successful_read"
    assert hass.states.get(entity) is not None
    first = coordinator.last_success_at
    assert first is not None
    assert hass.states.get(entity).state == first.replace(microsecond=0).isoformat()

    freezer.tick(15)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    second = coordinator.last_success_at
    assert second > first
    assert hass.states.get(entity).state == second.replace(microsecond=0).isoformat()

    mock_client.taken = lambda *_: True
    freezer.tick(15)
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert coordinator.last_success_at == second


async def test_set_away_reports_both_timestamps(
    hass: HomeAssistant, setup_integration, events, mock_client
):
    await hass.services.async_call(
        DOMAIN, "set_away",
        {"begin": "2027-01-10T08:00:00+00:00", "end": "2027-01-17T08:00:00+00:00"},
        blocking=True)

    assert [e.data["key"] for e in events] == ["away_begin", "away_end"]
    assert [e.data["address"] for e in events] == [6, 8]
    assert {e.data["outcome"] for e in events} == {"applied"}
    assert all(e.data["new"] == e.data["read_back"] > 0 for e in events)


async def test_set_away_not_kept_is_not_applied(
    hass: HomeAssistant, setup_integration, events, mock_client
):
    original = mock_client.write_registers

    async def keep_other(address, values=(), **kwargs):
        return await original(address, values=[v + 1 for v in values], **kwargs)

    mock_client.write_registers = keep_other
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            DOMAIN, "set_away",
            {"begin": "2027-01-10T08:00:00+00:00",
             "end": "2027-01-17T08:00:00+00:00"},
            blocking=True)

    assert raised.value.translation_key == "write_not_applied"
    assert {e.data["outcome"] for e in events} == {"not_applied"}
    assert len(events) == 2


async def test_clear_away_reports_and_a_dead_unit_is_heard(
    hass: HomeAssistant, setup_integration, events, mock_client
):
    await hass.services.async_call(DOMAIN, "clear_away", {}, blocking=True)
    assert [(e.data["key"], e.data["outcome"], e.data["new"]) for e in events] == [
        ("away_begin", "applied", 0), ("away_end", "applied", 0)]

    events.clear()
    mock_client.silent = lambda *_: True
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "clear_away", {}, blocking=True)
    # The first timestamp got no answer, so the second is not tried.
    assert [(e.data["key"], e.data["outcome"]) for e in events] == [
        ("away_begin", "no_answer")]
