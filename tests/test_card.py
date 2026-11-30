"""Bundled card: the sensor it reads names the Venus entities of the setup,
and the card file is served."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.venus_surplus.const import CONF_VENUS_AC_INVERT, CONF_VENUS_PV, DOMAIN
from custom_components.venus_surplus.controller import VenusController
from custom_components.venus_surplus.frontend import CARD_FILENAME, CARD_URL, URL_BASE, async_serve_card

from .test_repairs import DATA


async def test_card_sources_name_the_venus_entities(hass: HomeAssistant, enable_custom_integrations) -> None:
    data = {**DATA, CONF_VENUS_AC_INVERT: True, CONF_VENUS_PV: ["sensor.venus_mppt1", "sensor.venus_mppt2"]}
    entry = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}_select.venus_force_mode", title="Venus", data=data)
    entry.add_to_hass(hass)
    sources = VenusController(hass, entry).card_sources()
    assert sources == {
        "soc_entity": "sensor.venus_soc",
        "ac_power_entity": "sensor.venus_ac_power",
        "ac_power_inverted": True,
        "pv_entities": ["sensor.venus_mppt1", "sensor.venus_mppt2"],
        "pv_seen": [],
        "capacity_entity": None,
        "capacity_fallback_kwh": 5.12,
        "primary_power_entity": None,
        "primary_power_inverted": False,
        "primary_soc_entity": None,
    }


# The sun dependency sets up its own polled sensors; their timer outlives the test.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_setup_serves_the_card_and_fills_the_attributes(hass: HomeAssistant, enable_custom_integrations, expected_lingering_timers) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}_select.venus_force_mode", title="Venus", data=DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.venus_target_mode")
    assert state is not None
    assert state.attributes["soc_entity"] == "sensor.venus_soc"
    assert state.attributes["ac_power_entity"] == "sensor.venus_ac_power"
    assert state.attributes["pv_entities"] == []

    assert CARD_URL == "/venus_surplus_files/venus-surplus-card.js"
    card = Path(__file__).parents[1] / "custom_components" / DOMAIN / "frontend" / CARD_FILENAME
    assert card.is_file()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_card_is_checked_for_a_new_version_on_every_load(hass: HomeAssistant, hass_client_no_auth) -> None:
    assert await async_setup_component(hass, "http", {})
    await async_serve_card(hass)
    await async_serve_card(hass)  # a second entry setting up registers nothing again
    client = await hass_client_no_auth()

    card = await client.get(CARD_URL)
    assert card.status == 200
    assert card.headers["Cache-Control"] == "no-cache"
    assert "venus-surplus-card" in await card.text()
    # nothing else below the URL base is reachable
    assert (await client.get(f"{URL_BASE}/other.js")).status == 404


async def test_a_failed_registration_is_retried_by_the_next_setup(hass: HomeAssistant) -> None:
    with patch("custom_components.venus_surplus.frontend.async_serve_files", side_effect=OSError("no directory")):
        with pytest.raises(OSError):
            await async_serve_card(hass)
    with patch("custom_components.venus_surplus.frontend.async_serve_files") as serve:
        await async_serve_card(hass)
        await async_serve_card(hass)
    assert serve.call_count == 1
    assert serve.call_args.args[1] == URL_BASE
    assert serve.call_args.kwargs["files"] == [CARD_FILENAME]


async def test_an_mppt_input_that_delivered_once_stays_known(hass: HomeAssistant, enable_custom_integrations) -> None:
    data = {**DATA, CONF_VENUS_PV: ["sensor.venus_mppt1", "sensor.venus_mppt2"]}
    entry = MockConfigEntry(domain=DOMAIN, unique_id=f"{DOMAIN}_select.venus_force_mode", title="Venus", data=data)
    entry.add_to_hass(hass)
    controller = VenusController(hass, entry)
    hass.states.async_set("sensor.venus_mppt1", "0")
    hass.states.async_set("sensor.venus_mppt2", "120")
    assert controller._venus_pv() == 120
    await hass.async_block_till_done()
    assert controller.card_sources()["pv_seen"] == ["sensor.venus_mppt2"]

    # at night the input reads 0 W and is still known; the unused one never appears
    hass.states.async_set("sensor.venus_mppt2", "0")
    assert controller._venus_pv() == 0
    assert controller.card_sources()["pv_seen"] == ["sensor.venus_mppt2"]

    # and it survives a restart
    restarted = VenusController(hass, entry)
    await restarted.async_start()
    assert restarted.card_sources()["pv_seen"] == ["sensor.venus_mppt2"]
    await restarted.async_stop()
    await hass.async_block_till_done()
