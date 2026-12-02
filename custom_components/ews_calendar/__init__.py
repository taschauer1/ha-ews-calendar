"""Exchange calendar via EWS."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .api import EwsCalendarClient
from .const import CONF_EMAIL, CONF_SERVER, DOMAIN
from .coordinator import EwsCalendarCoordinator
from .services import async_setup_services

PLATFORMS = [Platform.CALENDAR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type EwsCalendarConfigEntry = ConfigEntry[EwsCalendarCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services once, independent of config entries."""
    async_setup_services(hass)
    return True


def create_client(hass: HomeAssistant, data: dict) -> EwsCalendarClient:
    """Build a client from config entry data."""
    return EwsCalendarClient(
        server=data[CONF_SERVER],
        email=data[CONF_EMAIL],
        username=data[CONF_USERNAME],
        password=data[CONF_PASSWORD],
        time_zone=hass.config.time_zone,
    )


async def async_setup_entry(hass: HomeAssistant, entry: EwsCalendarConfigEntry) -> bool:
    """Set up the calendar from a config entry."""
    coordinator = EwsCalendarCoordinator(hass, entry, create_client(hass, entry.data))
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EwsCalendarConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await hass.async_add_executor_job(entry.runtime_data.client.close)
    return unloaded
