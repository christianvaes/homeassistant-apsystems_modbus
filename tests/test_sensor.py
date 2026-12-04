"""Tests for the sensors created from the mock ECU."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from modbus_connection import ModbusTimeoutError
from modbus_connection.mock import MockModbusConnection, MockModbusUnit
import pytest

from homeassistant.const import CONF_MAC, STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.apsystems_modbus.const import (
    CONF_INSTALLATION_POWER,
    CONF_INVERTERS,
    DOMAIN,
)
from custom_components.apsystems_modbus.lifetime import async_request_start

from .conftest import INVERTERS, set_float32


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_ecu_totals(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)

    power = hass.states.get("sensor.apsystems_ecu_power")
    assert power is not None
    assert float(power.state) == pytest.approx(710.0)
    assert power.attributes["unit_of_measurement"] == "W"

    energy = hass.states.get("sensor.apsystems_ecu_energy_today")
    assert energy is not None
    assert float(energy.state) == pytest.approx(1.096, abs=0.001)
    assert energy.attributes["unit_of_measurement"] == "kWh"
    assert "state_class" not in energy.attributes

    online = hass.states.get("sensor.apsystems_ecu_inverters_online")
    assert online is not None
    assert online.state == "2"

    updated = hass.states.get("sensor.apsystems_ecu_last_data_update")
    assert updated is not None
    assert updated.attributes["device_class"] == "timestamp"


async def test_inverter_sensors(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    prefix = "sensor.inverter_704000000001_"

    assert float(hass.states.get(f"{prefix}power").state) == 204.0
    assert float(hass.states.get(f"{prefix}energy_today").state) == pytest.approx(
        0.554, abs=0.001
    )
    assert float(hass.states.get(f"{prefix}ac_voltage").state) == 228.0
    assert float(hass.states.get(f"{prefix}frequency").state) == pytest.approx(49.98)
    assert float(hass.states.get(f"{prefix}temperature").state) == 24.0
    assert hass.states.get(f"{prefix}status").state == "mppt"
    assert hass.states.get(f"{prefix}event_code").state == "OK"
    assert "state_class" not in hass.states.get(f"{prefix}energy_today").attributes
    # States carry no float32 noise: at most three decimals.
    for key in (
        "ac_current",
        "panel_1_voltage",
        "panel_2_current",
        "panel_1_power",
        "energy_today",
    ):
        decimals = hass.states.get(f"{prefix}{key}").state.partition(".")[2]
        assert len(decimals) <= 3, key
    assert float(hass.states.get(f"{prefix}panel_1_voltage").state) == pytest.approx(
        34.0, abs=0.1
    )
    assert float(hass.states.get(f"{prefix}panel_2_power").state) == pytest.approx(
        115.0, abs=1
    )


async def test_only_the_panels_the_model_has(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    registry = er.async_get(hass)

    enabled = registry.async_get("sensor.inverter_704000000001_panel_2_voltage")
    assert enabled is not None
    assert enabled.disabled_by is None

    # A DS3 has two panels, and the technical AC values are not offered.
    for key in ("dc_voltage_3", "dc_power_4", "apparent_power", "power_factor"):
        assert (
            registry.async_get_entity_id("sensor", DOMAIN, f"704000000001-{key}")
            is None
        )


async def test_devices(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    registry = dr.async_get(hass)

    ecu = registry.async_get_device_by_identifier(
        (DOMAIN, "ecu-704000000001"), mock_config_entry.entry_id
    )
    assert ecu is not None
    assert ecu.name == "APsystems ECU"
    assert ecu.manufacturer == "APsystems"

    inverter = registry.async_get_device_by_identifier(
        (DOMAIN, "703000000002"), mock_config_entry.entry_id
    )
    assert inverter is not None
    assert inverter.name == "Inverter 703000000002"
    assert inverter.model == "DS3"
    assert inverter.sw_version is None
    assert inverter.via_device_id == ecu.id


def entry_with_mac() -> MockConfigEntry:
    """A config entry for the mock ECU that knows the MAC address of the ECU."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="APsystems ECU",
        unique_id="704000000001",
        data={
            "host": "192.0.2.10",
            "port": 502,
            CONF_MAC: "80:97:1b:00:00:01",
            CONF_INVERTERS: INVERTERS,
        },
    )


async def test_ecu_device_has_its_model_and_mac(
    hass: HomeAssistant, mock_ecu: MockModbusConnection
) -> None:
    entry = entry_with_mac()
    await setup_entry(hass, entry)

    ecu = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "ecu-704000000001"), entry.entry_id
    )
    assert ecu is not None
    assert ecu.name == "APsystems ECU"
    assert ecu.model == "ECU"
    assert ecu.connections == {(dr.CONNECTION_NETWORK_MAC, "80:97:1b:00:00:01")}


async def test_setup_uses_no_deprecated_home_assistant_api(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await setup_entry(hass, entry_with_mac())

    assert "Detected that custom integration 'apsystems_modbus'" not in caplog.text


ECU_ENTITY_IDS = {
    "sensor.apsystems_ecu_power",
    "sensor.apsystems_ecu_energy_today",
    "sensor.apsystems_ecu_inverters_online",
    "sensor.apsystems_ecu_last_data_update",
    "sensor.apsystems_ecu_lifetime_energy",
    "sensor.apsystems_ecu_lifetime_peak_power",
    "binary_sensor.apsystems_ecu_inverters_enabled",
    "number.apsystems_ecu_power_limit",
    "number.apsystems_ecu_power_limit_kw",
    "switch.apsystems_ecu_inverter_output",
}
INVERTER_ENTITY_IDS = {
    "sensor.inverter_{serial}_power",
    "sensor.inverter_{serial}_energy_today",
    "sensor.inverter_{serial}_ac_voltage",
    "sensor.inverter_{serial}_ac_current",
    "sensor.inverter_{serial}_frequency",
    "sensor.inverter_{serial}_temperature",
    "sensor.inverter_{serial}_status",
    "sensor.inverter_{serial}_event_code",
    "sensor.inverter_{serial}_panel_1_voltage",
    "sensor.inverter_{serial}_panel_1_current",
    "sensor.inverter_{serial}_panel_1_power",
    "sensor.inverter_{serial}_panel_2_voltage",
    "sensor.inverter_{serial}_panel_2_current",
    "sensor.inverter_{serial}_panel_2_power",
    "sensor.inverter_{serial}_lifetime_energy",
    "binary_sensor.inverter_{serial}_online",
}


async def test_entity_ids_are_english_in_every_language(
    hass: HomeAssistant, mock_ecu: MockModbusConnection
) -> None:
    """Shared automations must work in any language, so the ids never follow it.

    Home Assistant builds new entity ids from the names in the user's
    language. The names are English only, so the ids stay English. This also
    catches a renamed entity, which would change the id for new installs.
    """
    hass.config.language = "nl"
    # With an installation power, so the kW number exists as well.
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="APsystems ECU",
        unique_id="704000000001",
        data={"host": "192.0.2.10", "port": 502, CONF_INVERTERS: INVERTERS},
        options={CONF_INSTALLATION_POWER: 2.0},
    )
    await setup_entry(hass, entry)

    entity_ids = {
        item.entity_id
        for item in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }
    expected = ECU_ENTITY_IDS | {
        entity_id.format(serial=item["serial_number"])
        for item in INVERTERS
        for entity_id in INVERTER_ENTITY_IDS
    }
    assert entity_ids == expected


async def test_missing_inverter_goes_unavailable_totals_stay(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    peak = coordinator.ledger.peak_power

    # Missed once: the last values still count, also in the totals.
    mock_ecu.for_unit(2).fail_requests(ModbusTimeoutError())
    set_float32(mock_ecu.for_unit(1), 40144, 300.0)
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.inverter_703000000002_power").state == "506.0"
    assert hass.states.get("sensor.inverter_704000000001_power").state == "300.0"
    assert float(hass.states.get("sensor.apsystems_ecu_power").state) == 806.0
    assert hass.states.get("sensor.apsystems_ecu_inverters_online").state == "2"
    # Values of two different moments never make a new peak.
    assert coordinator.ledger.peak_power == peak

    # A quarter of an hour later its values no longer count.
    set_float32(mock_ecu.for_unit(1), 40144, 204.0)
    freezer.tick(timedelta(minutes=16))
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        hass.states.get("sensor.inverter_703000000002_power").state == STATE_UNAVAILABLE
    )
    assert hass.states.get("sensor.inverter_704000000001_power").state == "204.0"
    assert float(hass.states.get("sensor.apsystems_ecu_power").state) == 204.0
    # The daily total keeps the last complete sum.
    assert float(
        hass.states.get("sensor.apsystems_ecu_energy_today").state
    ) == pytest.approx(1.096, abs=0.001)
    assert hass.states.get("sensor.apsystems_ecu_inverters_online").state == "1"


def go_to_sleep(unit: MockModbusUnit, power: float) -> None:
    """Report an inverter as the ECU does after sunset: no grid, last power kept."""
    set_float32(unit, 40138, 0.0)
    set_float32(unit, 40146, 0.0)
    set_float32(unit, 40144, power)


async def test_power_is_0_while_no_inverter_is_online(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    go_to_sleep(mock_ecu.for_unit(1), 4.0)
    go_to_sleep(mock_ecu.for_unit(2), 1.0)
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.apsystems_ecu_inverters_online").state == "0"
    assert float(hass.states.get("sensor.apsystems_ecu_power").state) == 0.0
    assert hass.states.get("sensor.inverter_704000000001_power").state == "0.0"
    assert hass.states.get("sensor.inverter_703000000002_power").state == "0.0"
    # The power limit and the output switch still see what the ECU reports.
    assert coordinator.inverters[1].measurements.ac_power == 4.0


async def test_one_inverter_dropping_out_keeps_its_power(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    # During the day the ECU sometimes misses one inverter for a round.
    go_to_sleep(mock_ecu.for_unit(2), 506.0)
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.apsystems_ecu_inverters_online").state == "1"
    assert hass.states.get("sensor.inverter_703000000002_power").state == "506.0"
    assert float(hass.states.get("sensor.apsystems_ecu_power").state) == 710.0


async def test_removed_inverter_device_is_cleaned_up(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    registry = dr.async_get(hass)
    assert registry.async_get_device_by_identifier(
        (DOMAIN, "703000000002"), mock_config_entry.entry_id
    )

    # Reconfigured down to unit 1 only.
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_INVERTERS: INVERTERS[:1]},
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        registry.async_get_device_by_identifier(
            (DOMAIN, "703000000002"), mock_config_entry.entry_id
        )
        is None
    )
    assert registry.async_get_device_by_identifier(
        (DOMAIN, "704000000001"), mock_config_entry.entry_id
    )


async def test_lifetime_and_peak_sensors(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)

    lifetime = hass.states.get("sensor.apsystems_ecu_lifetime_energy")
    assert lifetime is not None
    assert float(lifetime.state) == pytest.approx(1.096, abs=0.001)
    assert lifetime.attributes["state_class"] == "total_increasing"
    assert lifetime.attributes["unit_of_measurement"] == "kWh"
    assert (
        float(hass.states.get("sensor.apsystems_ecu_lifetime_peak_power").state)
        == 710.0
    )


async def test_lifetime_stays_available_while_ecu_is_unreachable(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    for unit_id in (1, 2):
        mock_ecu.for_unit(unit_id).fail_requests(ModbusTimeoutError())
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.last_update_success is True
    assert hass.states.get("sensor.apsystems_ecu_power").state == "710.0"

    freezer.tick(timedelta(minutes=16))
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert coordinator.last_update_success is False
    assert hass.states.get("sensor.apsystems_ecu_power").state == STATE_UNAVAILABLE
    lifetime = hass.states.get("sensor.apsystems_ecu_lifetime_energy")
    assert float(lifetime.state) == pytest.approx(1.096, abs=0.001)


async def test_last_data_update_changes_only_with_new_values(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    entity_id = "sensor.apsystems_ecu_last_data_update"
    await setup_entry(hass, mock_config_entry)
    before = hass.states.get(entity_id).state

    # A restart while the ECU is silent keeps the time from before.
    freezer.tick(timedelta(minutes=10))
    for unit_id in (1, 2):
        mock_ecu.for_unit(unit_id).fail_requests(ModbusTimeoutError())
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == before

    # The ECU answers again with the same values, as at night.
    for unit_id in (1, 2):
        mock_ecu.for_unit(unit_id).fail_requests(None)
    coordinator = mock_config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == before

    # New values move it on.
    set_float32(mock_ecu.for_unit(1), 40154, 600.0)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state != before


async def test_last_data_update_keeps_its_time_over_a_restart_at_night(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    entity_id = "sensor.apsystems_ecu_last_data_update"
    # Night: the counters stand at 0 after the reset.
    for unit_id in (1, 2):
        set_float32(mock_ecu.for_unit(unit_id), 40154, 0.0)
    await setup_entry(hass, mock_config_entry)
    before = hass.states.get(entity_id).state

    # A restart on the next ECU day, with nothing of today in storage yet.
    freezer.tick(timedelta(days=1))
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == before


async def test_lifetime_survives_removing_and_adding_again(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    mock_config_entry.runtime_data.ledger.calibrate(21_971_040)
    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    again = MockConfigEntry(
        domain=DOMAIN, unique_id="704000000001", data=dict(mock_config_entry.data)
    )
    await setup_entry(hass, again)
    lifetime = hass.states.get("sensor.apsystems_ecu_lifetime_energy")
    assert float(lifetime.state) == pytest.approx(21_971.04, abs=0.001)


async def test_lifetime_waits_for_its_start_value(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await async_request_start(hass, "704000000001", 21_971_040)
    # One inverter is not read at first, so the start value waits. Showing
    # the day's counters meanwhile would look like 21 MWh produced at once.
    mock_ecu.for_unit(2).fail_requests(ModbusTimeoutError())
    await setup_entry(hass, mock_config_entry)
    entity_id = "sensor.apsystems_ecu_lifetime_energy"
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get("sensor.apsystems_ecu_lifetime_peak_power").state != (
        STATE_UNAVAILABLE
    )

    mock_ecu.for_unit(2).fail_requests(None)
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert float(hass.states.get(entity_id).state) == pytest.approx(21_971.04)


async def test_energy_today_follows_the_ecu_and_lifetime_stays_guarded(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    lifetime = float(hass.states.get("sensor.apsystems_ecu_lifetime_energy").state)

    # The ECU resets its daily counters during the night.
    for unit_id in (1, 2):
        set_float32(mock_ecu.for_unit(unit_id), 40154, 0.0)
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert float(hass.states.get("sensor.apsystems_ecu_energy_today").state) == 0.0
    assert (
        float(hass.states.get("sensor.inverter_704000000001_energy_today").state) == 0.0
    )
    assert (
        float(hass.states.get("sensor.apsystems_ecu_lifetime_energy").state) == lifetime
    )

    # After an ECU restart the old value comes back for a while: today shows it,
    # the lifetime does not count it again.
    set_float32(mock_ecu.for_unit(1), 40154, 554.08)
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert float(
        hass.states.get("sensor.inverter_704000000001_energy_today").state
    ) == pytest.approx(0.554, abs=0.001)
    assert (
        float(hass.states.get("sensor.apsystems_ecu_lifetime_energy").state) == lifetime
    )


async def test_impossible_daily_counter_is_left_out(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data

    set_float32(mock_ecu.for_unit(1), 40154, 3.0e9)
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert float(
        hass.states.get("sensor.inverter_704000000001_energy_today").state
    ) == pytest.approx(0.554, abs=0.001)


async def test_technical_sensors_are_diagnostic(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    await setup_entry(hass, mock_config_entry)
    registry = er.async_get(hass)
    for entity_id in (
        "sensor.inverter_703000000002_ac_voltage",
        "sensor.inverter_703000000002_panel_1_power",
        "sensor.inverter_703000000002_temperature",
    ):
        assert (
            registry.async_get(entity_id).entity_category is EntityCategory.DIAGNOSTIC
        )
    assert (
        registry.async_get("sensor.inverter_703000000002_power").entity_category is None
    )


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        (0x0200, 0, "Under frequency"),
        (0x0080, 0x0200, "Over temperature, Under frequency"),
        (0x0400, 0, "AC over voltage"),
        (0, 0x8000, "HW test failure"),
        (0, 0, "OK"),
        (0xFFFF, 0, "unknown"),
    ],
)
async def test_event_code_in_plain_words(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
    *,
    first: int,
    second: int,
    expected: str,
) -> None:
    unit = mock_ecu.for_unit(1)
    unit.holding[40110] = first
    unit.holding[40111] = second
    await setup_entry(hass, mock_config_entry)

    state = hass.states.get("sensor.inverter_704000000001_event_code")
    assert state.state == expected


async def test_event_code_with_every_event_stays_a_valid_state(
    hass: HomeAssistant,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    unit = mock_ecu.for_unit(1)
    unit.holding[40110] = 0x7FFF
    unit.holding[40111] = 0x8000
    await setup_entry(hass, mock_config_entry)

    state = hass.states.get("sensor.inverter_704000000001_event_code")
    assert state.state.startswith("Ground fault, ")
    assert len(state.state) <= 255


def put_firmware(mock_ecu: MockModbusConnection, unit_id: int, text: str) -> None:
    raw = text.encode().ljust(16, b"\x00")
    unit = mock_ecu.for_unit(unit_id)
    for index in range(8):
        unit.holding[40044 + index] = int.from_bytes(raw[2 * index : 2 * index + 2])


async def test_inverter_firmware_becomes_the_device_version(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_ecu: MockModbusConnection,
    mock_config_entry: MockConfigEntry,
) -> None:
    put_firmware(mock_ecu, 1, "V626003")
    put_firmware(mock_ecu, 2, "V0")
    await setup_entry(hass, mock_config_entry)

    first = device_registry.async_get_device_by_identifier(
        (DOMAIN, "704000000001"), mock_config_entry.entry_id
    )
    second = device_registry.async_get_device_by_identifier(
        (DOMAIN, "703000000002"), mock_config_entry.entry_id
    )
    assert first.sw_version == "V626003"
    assert second.sw_version is None

    # An update of the inverter shows at the next poll.
    put_firmware(mock_ecu, 1, "V627000")
    await mock_config_entry.runtime_data.async_refresh()
    first = device_registry.async_get_device_by_identifier(
        (DOMAIN, "704000000001"), mock_config_entry.entry_id
    )
    assert first.sw_version == "V627000"
