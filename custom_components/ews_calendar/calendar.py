"""Calendar entity for an Exchange mailbox."""

from __future__ import annotations

import datetime as dt
from typing import Any

from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.components.calendar.const import (
    EVENT_DESCRIPTION,
    EVENT_END,
    EVENT_LOCATION,
    EVENT_RRULE,
    EVENT_START,
    EVENT_SUMMARY,
    CalendarEventStatus,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import EwsCalendarConfigEntry
from .api import (
    EwsAuthError,
    EwsEvent,
    EwsMailboxError,
    EwsNotEditableError,
    EwsNotFoundError,
)
from .const import DOMAIN
from .coordinator import EwsCalendarCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EwsCalendarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the calendar entity."""
    async_add_entities([EwsCalendarEntity(entry.runtime_data, entry)])


def _to_calendar_event(event: EwsEvent) -> CalendarEvent:
    if event.all_day:
        start, end = event.start, event.end
    else:
        start, end = dt_util.as_local(event.start), dt_util.as_local(event.end)
    return CalendarEvent(
        start=start,
        end=end,
        summary=event.subject,
        description=event.description,
        location=event.location,
        uid=event.item_id,
        status=CalendarEventStatus.TENTATIVE if event.tentative else None,
    )


class EwsCalendarEntity(CoordinatorEntity[EwsCalendarCoordinator], CalendarEntity):
    """The default calendar of one Exchange mailbox."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )

    def __init__(
        self, coordinator: EwsCalendarCoordinator, entry: EwsCalendarConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Microsoft Exchange",
            model="EWS",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def event(self) -> CalendarEvent | None:
        """Return the current or next event."""
        now = dt_util.now()
        for event in self.coordinator.data or []:
            calendar_event = _to_calendar_event(event)
            if calendar_event.end_datetime_local > now:
                return calendar_event
        return None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: dt.datetime, end_date: dt.datetime
    ) -> list[CalendarEvent]:
        """Return events in a range (with description)."""
        events = await self._run(
            self.coordinator.client.list_events, start_date, end_date, True
        )
        return [_to_calendar_event(event) for event in events]

    async def async_create_event(self, **kwargs: Any) -> None:
        """Create an appointment without attendees."""
        if kwargs.get(EVENT_RRULE):
            raise HomeAssistantError(
                "Wiederkehrende Termine bitte in Outlook anlegen."
            )
        start, end = _validate_range(kwargs[EVENT_START], kwargs[EVENT_END])
        await self._run(
            self.coordinator.client.create_event,
            kwargs[EVENT_SUMMARY],
            start,
            end,
            kwargs.get(EVENT_DESCRIPTION),
            kwargs.get(EVENT_LOCATION),
        )
        await self.coordinator.async_request_refresh()

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Change an own appointment (for series: this occurrence only)."""
        if event.get(EVENT_RRULE):
            raise HomeAssistantError(
                "Wiederholungen bitte in Outlook ändern."
            )
        start, end = _validate_range(event[EVENT_START], event[EVENT_END])
        await self._run(
            self.coordinator.client.update_event,
            uid,
            event[EVENT_SUMMARY],
            start,
            end,
            event.get(EVENT_DESCRIPTION),
            event.get(EVENT_LOCATION),
        )
        await self.coordinator.async_request_refresh()

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Delete an own appointment (for series: this occurrence only)."""
        await self._run(self.coordinator.client.delete_event, uid)
        await self.coordinator.async_request_refresh()

    async def _run(self, func, *args):
        try:
            return await self.hass.async_add_executor_job(func, *args)
        except EwsAuthError as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                "Anmeldung abgelehnt - bitte Passwort neu eingeben."
            ) from err
        except EwsNotEditableError as err:
            raise HomeAssistantError(
                f"„{err}“ ist eine Besprechung - bitte in Outlook ändern."
            ) from err
        except EwsNotFoundError as err:
            raise HomeAssistantError("Termin nicht mehr vorhanden.") from err
        except EwsMailboxError as err:
            raise HomeAssistantError(f"Kein Zugriff auf das Postfach: {err}") from err
        except Exception as err:
            raise HomeAssistantError(f"Exchange nicht erreichbar: {err}") from err


def _validate_range(
    start: dt.date | dt.datetime, end: dt.date | dt.datetime
) -> tuple[dt.date | dt.datetime, dt.date | dt.datetime]:
    if isinstance(start, dt.datetime) != isinstance(end, dt.datetime):
        raise HomeAssistantError("Beginn und Ende müssen beide ganztägig sein oder beide eine Uhrzeit haben.")
    if isinstance(start, dt.datetime):
        if start.tzinfo is None:
            start = start.replace(tzinfo=dt_util.get_default_time_zone())
        if end.tzinfo is None:
            end = end.replace(tzinfo=dt_util.get_default_time_zone())
    if end <= start:
        raise HomeAssistantError("Das Ende muss nach dem Beginn liegen.")
    return start, end
