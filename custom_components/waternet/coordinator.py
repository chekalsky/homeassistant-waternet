"""Daily tariff coordinator."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    TimestampDataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    DOMAIN,
    PRICE_CHANGE_NOTIFICATION_ID,
    PRICE_PER_M3_PRECISION,
    STANDING_CHARGE_PRECISION,
)
from .tariffs import TARIFF_URL, Tariffs, fetch_tariffs

_LOGGER = logging.getLogger(__name__)


def price_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, str]]:
    """Store the last prices at sensor precision across Home Assistant restarts."""
    return Store(hass, 1, f"{DOMAIN}.{entry_id}.prices", atomic_writes=True)


class WaternetCoordinator(TimestampDataUpdateCoordinator[Tariffs]):
    """Fetch Waternet tariffs once a day."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(hours=24),
        )
        self._store = price_store(hass, entry.entry_id)
        self._last_prices: dict[str, str] | None = None
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, DOMAIN)},
            name="Waternet",
            manufacturer="Waternet",
            model="Drinkwater tarieven",
            configuration_url=TARIFF_URL,
        )

    async def _async_setup(self) -> None:
        self._last_prices = await self._store.async_load()

    async def _async_update_data(self) -> Tariffs:
        try:
            tariffs = await fetch_tariffs(async_get_clientsession(self.hass))
        except Exception as err:
            raise UpdateFailed(str(err) or type(err).__name__) from err

        # The liter price is the same rate in a different unit.
        prices = {
            "price_per_m3": f"{tariffs.price_per_m3:.{PRICE_PER_M3_PRECISION}f}",
            "standing_charge": f"{tariffs.standing_charge_incl_vat:.{STANDING_CHARGE_PRECISION}f}",
        }
        if prices != self._last_prices:
            if self._last_prices is not None:
                self._notify_price_change(self._last_prices, prices, tariffs.year)
            self._last_prices = prices
            await self._store.async_save(prices)
        return tariffs

    def _notify_price_change(
        self, previous: dict[str, str], current: dict[str, str], year: int
    ) -> None:
        """Combine all changed prices into a single Home Assistant notification."""
        dutch = self.hass.config.language == "nl"
        labels = {
            "price_per_m3": "Prijs per m³" if dutch else "Price per m³",
            "standing_charge": "Vaste kosten per jaar"
            if dutch
            else "Annual standing charge",
        }
        changes = [
            f"- {label} €{previous[key]} → **€{current[key]}**"
            for key, label in labels.items()
            if previous[key] != current[key]
        ]
        message = "\n".join(changes)
        if dutch:
            message = message.replace(".", ",")
        persistent_notification.async_create(
            self.hass,
            f"{message}\n\n[Waternet {year}]({TARIFF_URL})",
            title="Waternet-tarieven gewijzigd" if dutch else "Waternet prices changed",
            notification_id=PRICE_CHANGE_NOTIFICATION_ID,
        )
