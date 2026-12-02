"""Polls the upcoming events for the entity state."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import EwsAuthError, EwsCalendarClient, EwsEvent
from .const import DOMAIN, UPCOMING_WINDOW, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)


class EwsCalendarCoordinator(DataUpdateCoordinator[list[EwsEvent]]):
    """Loads events from now until UPCOMING_WINDOW."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: EwsCalendarClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client

    async def _async_update_data(self) -> list[EwsEvent]:
        now = dt_util.utcnow()
        try:
            events = await self.hass.async_add_executor_job(
                self.client.list_events, now, now + UPCOMING_WINDOW
            )
        except EwsAuthError as err:
            # Stops polling until reauth, so a changed password cannot lock the account.
            raise ConfigEntryAuthFailed("Anmeldung abgelehnt") from err
        except Exception as err:
            raise UpdateFailed(f"Kalender nicht abrufbar: {err}") from err
        return sorted(events, key=lambda e: _sort_key(e))


def _sort_key(event: EwsEvent):
    return dt_util.start_of_local_day(event.start) if event.all_day else event.start
