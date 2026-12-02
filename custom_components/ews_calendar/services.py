"""Integration services: events with uid and categories, create/patch with Exchange fields.

The core calendar services know neither categories nor free/busy and do not return
uids, so automations could not find "their" events again reliably.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import voluptuous as vol

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util

from .api import (
    SHOW_AS,
    EwsAuthError,
    EwsEvent,
    EwsNotEditableError,
    EwsNotFoundError,
)
from .const import DOMAIN

SERVICE_GET_EVENTS = "get_events"
SERVICE_CREATE_EVENT = "create_event"
SERVICE_UPDATE_EVENT = "update_event"
SERVICE_DELETE_EVENT = "delete_event"

GET_EVENTS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required("start_date_time"): cv.datetime,
        vol.Required("end_date_time"): cv.datetime,
        vol.Optional("category"): cv.string,
    }
)

# Times: either start_date_time + end_date_time, or start_date + end_date for an all-day
# event (end_date exclusive, as in the core calendar services).
TIME_KEYS = ("start_date_time", "end_date_time", "start_date", "end_date")

CREATE_EVENT_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_ENTITY_ID): cv.entity_id,
            vol.Required("summary"): cv.string,
            vol.Optional("start_date_time"): cv.datetime,
            vol.Optional("end_date_time"): cv.datetime,
            vol.Optional("start_date"): cv.date,
            vol.Optional("end_date"): cv.date,
            vol.Optional("description"): cv.string,
            vol.Optional("location"): cv.string,
            vol.Optional("categories"): vol.All(cv.ensure_list, [cv.string]),
            vol.Optional("show_as", default="busy"): vol.In(list(SHOW_AS)),
            vol.Optional("reminder_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=40320)),
        }
    ),
    cv.has_at_least_one_key("start_date_time", "start_date"),
)

UPDATE_EVENT_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_ENTITY_ID): cv.entity_id,
            vol.Required("uid"): cv.string,
            vol.Optional("summary"): cv.string,
            vol.Optional("description"): vol.Any(None, cv.string),
            vol.Optional("location"): vol.Any(None, cv.string),
            vol.Optional("categories"): vol.All(cv.ensure_list, [cv.string]),
            vol.Optional("start_date_time"): cv.datetime,
            vol.Optional("end_date_time"): cv.datetime,
            vol.Optional("start_date"): cv.date,
            vol.Optional("end_date"): cv.date,
        }
    ),
    cv.has_at_least_one_key(
        "summary", "description", "location", "categories", "start_date_time", "start_date"
    ),
)

DELETE_EVENT_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required("uid"): cv.string,
    }
)


def _times(data: dict[str, Any]) -> tuple[dt.date | dt.datetime, dt.date | dt.datetime] | None:
    """Start and end from the service data: datetimes (local) or dates (all-day), None if not given."""
    timed = ("start_date_time" in data, "end_date_time" in data)
    dated = ("start_date" in data, "end_date" in data)
    if any(timed) and any(dated):
        raise ServiceValidationError("Entweder start_date_time/end_date_time oder start_date/end_date angeben.")
    if timed[0] != timed[1] or dated[0] != dated[1]:
        raise ServiceValidationError("Beginn und Ende nur gemeinsam angeben.")
    if all(timed):
        start, end = _local(data["start_date_time"]), _local(data["end_date_time"])
    elif all(dated):
        start, end = data["start_date"], data["end_date"]
    else:
        return None
    if end <= start:
        raise ServiceValidationError("Das Ende muss nach dem Beginn liegen (end_date ist exklusiv).")
    return start, end


def _local(value: dt.datetime) -> dt.datetime:
    """Naive values mean Home Assistant's local time."""
    if value.tzinfo is None:
        return value.replace(tzinfo=dt_util.get_default_time_zone())
    return value


def _coordinator(hass: HomeAssistant, entity_id: str):
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or entry.platform != DOMAIN or entry.config_entry_id is None:
        raise ServiceValidationError(f"{entity_id} ist kein Exchange-Kalender dieser Integration.")
    config_entry = hass.config_entries.async_get_entry(entry.config_entry_id)
    if config_entry is None or not hasattr(config_entry, "runtime_data"):
        raise HomeAssistantError(f"{entity_id} ist nicht geladen.")
    return config_entry.runtime_data


def _as_dict(event: EwsEvent) -> dict[str, Any]:
    if event.all_day:
        start, end = event.start.isoformat(), event.end.isoformat()
    else:
        start = dt_util.as_local(event.start).isoformat()
        end = dt_util.as_local(event.end).isoformat()
    return {
        "uid": event.item_id,
        "summary": event.subject,
        "start": start,
        "end": end,
        "all_day": event.all_day,
        "description": event.description,
        "location": event.location,
        "categories": list(event.categories),
    }


async def _run(hass: HomeAssistant, coordinator, func, *args):
    try:
        return await hass.async_add_executor_job(func, *args)
    except EwsAuthError as err:
        coordinator.config_entry.async_start_reauth(hass)
        raise HomeAssistantError("Anmeldung abgelehnt - bitte Passwort neu eingeben.") from err
    except EwsNotEditableError as err:
        raise HomeAssistantError(f"„{err}“ ist eine Besprechung - bitte in Outlook ändern.") from err
    except EwsNotFoundError as err:
        raise HomeAssistantError("Termin nicht mehr vorhanden.") from err
    except Exception as err:
        raise HomeAssistantError(f"Exchange nicht erreichbar: {err}") from err


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration services (once per Home Assistant instance)."""

    async def get_events(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call.data[ATTR_ENTITY_ID])
        start, end = _local(call.data["start_date_time"]), _local(call.data["end_date_time"])
        if end <= start:
            raise ServiceValidationError("Das Ende muss nach dem Beginn liegen.")
        events = await _run(
            hass, coordinator, coordinator.client.list_events, start, end, True
        )
        category = call.data.get("category")
        if category is not None:
            wanted = category.casefold()
            events = [e for e in events if any(c.casefold() == wanted for c in e.categories)]
        events.sort(key=lambda e: _as_dict(e)["start"])
        return {"events": [_as_dict(e) for e in events]}

    async def create_event(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call.data[ATTR_ENTITY_ID])
        start, end = _times(call.data)
        uid = await _run(
            hass,
            coordinator,
            coordinator.client.create_event,
            call.data["summary"],
            start,
            end,
            call.data.get("description"),
            call.data.get("location"),
            call.data.get("categories"),
            call.data["show_as"],
            call.data.get("reminder_minutes"),
        )
        await coordinator.async_request_refresh()
        return {"uid": uid}

    async def update_event(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call.data[ATTR_ENTITY_ID])
        times = _times(call.data)
        changes: dict[str, Any] = {}
        for key, target in (
            ("summary", "subject"),
            ("description", "description"),
            ("location", "location"),
            ("categories", "categories"),
        ):
            if key in call.data:
                changes[target] = call.data[key]
        if times is not None:
            changes["start"], changes["end"] = times
        await _run(
            hass, coordinator, coordinator.client.patch_event, call.data["uid"], changes
        )
        await coordinator.async_request_refresh()

    async def delete_event(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call.data[ATTR_ENTITY_ID])
        await _run(hass, coordinator, coordinator.client.delete_event, call.data["uid"])
        await coordinator.async_request_refresh()

    hass.services.async_register(
        DOMAIN, SERVICE_GET_EVENTS, get_events, GET_EVENTS_SCHEMA, SupportsResponse.ONLY
    )
    hass.services.async_register(
        DOMAIN, SERVICE_CREATE_EVENT, create_event, CREATE_EVENT_SCHEMA, SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, SERVICE_UPDATE_EVENT, update_event, UPDATE_EVENT_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_DELETE_EVENT, delete_event, DELETE_EVENT_SCHEMA
    )
