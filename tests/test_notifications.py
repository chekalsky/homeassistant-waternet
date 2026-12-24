"""Exercise price changes with Home Assistant's storage and notifications."""

from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

import pytest

pytest.importorskip("homeassistant")

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from custom_components.waternet import async_remove_entry, async_setup_entry
from custom_components.waternet.tariffs import TARIFF_URL, Tariffs

INITIAL = Tariffs(2026, 1.18, 0.437, 9.0, 90.55)


class TestPriceNotifications(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.hass = HomeAssistant(self.enterContext(TemporaryDirectory()))
        self.hass.config_entries = Mock(spec=ConfigEntries)
        self.entry = Mock(entry_id="test", state=ConfigEntryState.SETUP_IN_PROGRESS)
        self.enterContext(
            patch("custom_components.waternet.coordinator.async_get_clientsession")
        )
        self.fetch = self.enterContext(
            patch("custom_components.waternet.coordinator.fetch_tariffs")
        )
        self.fetch.return_value = INITIAL
        self.events = []

        @callback
        def capture(update_type, notifications):
            self.events.append((update_type, notifications["waternet_price_change"]))

        self.addCleanup(
            persistent_notification.async_register_callback(self.hass, capture)
        )
        await async_setup_entry(self.hass, self.entry)
        self.coordinator = self.entry.runtime_data

    async def test_no_change(self) -> None:
        """Initial setup, year rollover and sub-precision differences stay quiet."""
        self.fetch.return_value = replace(INITIAL, year=2027, water_eur_m3=1.180001)
        await self.coordinator.async_refresh()
        assert self.coordinator.data.year == 2027
        assert not self.events

    async def test_recovery_and_repeat(self) -> None:
        """Keep the last good prices after a failed fetch and alert once on recovery."""
        self.fetch.side_effect = ValueError("missing price")
        await self.coordinator.async_refresh()
        assert not self.coordinator.last_update_success
        assert self.coordinator.data == INITIAL
        assert not self.events

        self.fetch.side_effect = None
        self.fetch.return_value = replace(INITIAL, water_eur_m3=1.20)
        await self.coordinator.async_refresh()
        await self.coordinator.async_refresh()
        [(kind, notification)] = self.events
        assert kind == "added"
        assert "€1.7625 → **€1.7843**" in notification["message"]
        assert "standing charge" not in notification["message"]

    async def test_reload_and_removal(self) -> None:
        """Catch both changes across reloads, then forget prices on removal."""
        self.fetch.return_value = replace(
            INITIAL, year=2027, water_eur_m3=1.20, standing_charge_eur_year=89
        )
        await async_setup_entry(self.hass, self.entry)
        await async_setup_entry(self.hass, self.entry)
        [(_, notification)] = self.events
        assert "€1.7625 → **€1.7843**" in notification["message"]
        assert "€98.70 → **€97.01**" in notification["message"]
        assert f"[Waternet 2027]({TARIFF_URL})" in notification["message"]

        await async_remove_entry(self.hass, self.entry)
        self.fetch.return_value = INITIAL
        await async_setup_entry(self.hass, self.entry)
        assert [event[0] for event in self.events] == ["added", "removed"]

    async def test_dutch_standing_charge(self) -> None:
        """Later changes update the same notification and only show changed rates."""
        self.hass.config.language = "nl"
        self.fetch.return_value = replace(INITIAL, standing_charge_eur_year=89)
        await self.coordinator.async_refresh()
        self.fetch.return_value = INITIAL
        await self.coordinator.async_refresh()
        assert [event[0] for event in self.events] == ["added", "updated"]
        notification = self.events[-1][1]
        assert notification["title"] == "Waternet-tarieven gewijzigd"
        assert "Vaste kosten per jaar €97,01 → **€98,70**" in notification["message"]
        assert "m³" not in notification["message"]
