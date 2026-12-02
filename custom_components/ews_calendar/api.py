"""Synchronous EWS client. Every method blocks and must run in the executor."""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import logging
import threading
import warnings
from zoneinfo import ZoneInfo

from exchangelib import (
    DELEGATE,
    NTLM,
    Account,
    CalendarItem,
    Configuration,
    Credentials,
    EWSDateTime,
    EWSTimeZone,
)
from exchangelib.errors import (
    EWSError,
    ErrorAccessDenied,
    ErrorInvalidIdMalformed,
    ErrorItemNotFound,
    ErrorNonExistentMailbox,
    TransportError,
    UnauthorizedError,
)
from exchangelib.protocol import BaseProtocol

from .const import REQUEST_TIMEOUT

_LOGGER = logging.getLogger(__name__)

# exchangelib only has a global timeout (default 120 s).
BaseProtocol.TIMEOUT = REQUEST_TIMEOUT

# Events created in other clients often carry "Customized Time Zone". exchangelib
# warns about it on every read; start/end are still correct (sent in UTC).
warnings.filterwarnings(
    "ignore",
    message=r"Cannot convert value .* to type 'EWSTimeZone'",
    category=UserWarning,
)

_LIST_FIELDS = (
    "id",
    "changekey",
    "subject",
    "start",
    "end",
    # Deliberately no "is_all_day" here: if exchangelib sees it, it converts all-day
    # start/end to dates using the item's own time zone - which is often unknown
    # ("Customized Time Zone", imported holidays) and then falls back to the
    # process time zone (UTC in the HA container): 25.12. became 24.12.
    # The all-day flag comes from a second, id-only query instead.
    "location",
    "type",
    "is_cancelled",
    "is_meeting",
    "legacy_free_busy_status",
    "categories",
)

# Service value -> EWS LegacyFreeBusyStatus
SHOW_AS = {
    "busy": "Busy",
    "free": "Free",
    "tentative": "Tentative",
    "oof": "OOF",
    "working_elsewhere": "WorkingElsewhere",
}


class EwsAuthError(Exception):
    """Credentials were rejected. Never retry automatically (account lockout)."""


class EwsConnectionError(Exception):
    """Server not reachable or answered unexpectedly."""


class EwsMailboxError(Exception):
    """Mailbox does not exist or the user has no access to it."""


class EwsNotFoundError(Exception):
    """The event no longer exists."""


class EwsNotEditableError(Exception):
    """The event is a meeting and must be changed in Outlook."""


@dataclass(frozen=True, slots=True)
class EwsEvent:
    """One calendar entry, already converted to plain Python types."""

    item_id: str
    subject: str
    start: dt.date | dt.datetime
    end: dt.date | dt.datetime
    all_day: bool
    location: str | None
    description: str | None
    tentative: bool
    categories: tuple[str, ...] = ()


def _to_plain_datetime(value: dt.datetime) -> dt.datetime:
    """EWSDateTime -> aware datetime in UTC with a stdlib tzinfo."""
    return dt.datetime.fromtimestamp(value.timestamp(), tz=dt.UTC)


class EwsCalendarClient:
    """Access to the default calendar of one mailbox via EWS (NTLM)."""

    def __init__(
        self, server: str, email: str, username: str, password: str, time_zone: str
    ) -> None:
        self._server = server
        self._email = email
        self._username = username
        self._password = password
        self._tz = EWSTimeZone(time_zone)
        self._account: Account | None = None
        # exchangelib sessions are thread-safe, but creating the account twice
        # in parallel would double the login attempts.
        self._lock = threading.Lock()

    # -- connection -----------------------------------------------------

    def _get_account(self) -> Account:
        with self._lock:
            if self._account is None:
                config = Configuration(
                    server=self._server,
                    credentials=Credentials(self._username, self._password),
                    auth_type=NTLM,
                )
                self._account = Account(
                    primary_smtp_address=self._email,
                    config=config,
                    autodiscover=False,
                    access_type=DELEGATE,
                    default_timezone=self._tz,
                )
            return self._account

    def close(self) -> None:
        """Close the HTTP sessions."""
        with self._lock:
            if self._account is not None:
                self._account.protocol.close()
                self._account = None

    def _call(self, func, *args):
        """Run an EWS operation and translate exchangelib errors."""
        try:
            return func(*args)
        except UnauthorizedError as err:
            # Drop the account so a reauth starts with fresh credentials.
            self._account = None
            raise EwsAuthError(str(err)) from err
        except (ErrorNonExistentMailbox, ErrorAccessDenied) as err:
            raise EwsMailboxError(str(err)) from err
        except (ErrorItemNotFound, ErrorInvalidIdMalformed) as err:
            raise EwsNotFoundError(str(err)) from err
        except (TransportError, EWSError, OSError) as err:
            raise EwsConnectionError(str(err)) from err

    def test(self) -> None:
        """Check login and calendar access with a tiny query."""
        now = dt.datetime.now(dt.UTC)
        self.list_events(now, now + dt.timedelta(hours=1))

    # -- reading --------------------------------------------------------

    def list_events(
        self, start: dt.datetime, end: dt.datetime, with_body: bool = False
    ) -> list[EwsEvent]:
        """Events overlapping [start, end), recurring series expanded."""
        return self._call(self._list_events, start, end, with_body)

    def _list_events(
        self, start: dt.datetime, end: dt.datetime, with_body: bool
    ) -> list[EwsEvent]:
        account = self._get_account()
        view_start, view_end = self._ews_datetime(start), self._ews_datetime(end)
        fields = _LIST_FIELDS + ("text_body",) if with_body else _LIST_FIELDS
        all_day_ids = {
            item.id
            for item in account.calendar.view(start=view_start, end=view_end).only(
                "id", "is_all_day"
            )
            if item.is_all_day
        }
        query = account.calendar.view(start=view_start, end=view_end).only(*fields)
        events = [
            self._convert(item, item.id in all_day_ids, with_body) for item in query
        ]
        return [event for event in events if event is not None]

    def _convert(
        self, item: CalendarItem, all_day: bool, with_body: bool
    ) -> EwsEvent | None:
        if item.is_cancelled:
            return None
        start, end = item.start, item.end
        if all_day:
            # Raw instants are midnight in the creator's zone; end is the next
            # midnight (exclusive, as Home Assistant expects).
            start = self._nearest_local_date(start)
            end = self._nearest_local_date(end)
            if end <= start:
                end = start + dt.timedelta(days=1)
        else:
            start = _to_plain_datetime(start)
            end = _to_plain_datetime(end)
        description = None
        if with_body and item.text_body:
            description = item.text_body.strip() or None
        return EwsEvent(
            item_id=item.id,
            subject=item.subject or "(ohne Betreff)",
            start=start,
            end=end,
            all_day=all_day,
            location=item.location or None,
            description=description,
            tentative=item.legacy_free_busy_status == "Tentative",
            categories=tuple(item.categories or ()),
        )

    def _nearest_local_date(self, value: dt.date | dt.datetime) -> dt.date:
        """Local date of a (near-)midnight instant.

        Adding 12 hours before taking the date also gives the intended day when
        the event was created in another zone (midnight there = some hours off here).
        """
        if isinstance(value, dt.datetime):
            local = dt.datetime.fromtimestamp(value.timestamp(), tz=ZoneInfo(self._tz.key))
            value = local + dt.timedelta(hours=12)
        return dt.date(value.year, value.month, value.day)

    # -- writing --------------------------------------------------------

    def create_event(
        self,
        subject: str,
        start: dt.date | dt.datetime,
        end: dt.date | dt.datetime,
        description: str | None,
        location: str | None,
        categories: list[str] | None = None,
        show_as: str = "busy",
        reminder_minutes: int | None = None,
    ) -> str:
        """Create a plain appointment (no attendees). Returns the item id.

        Without reminder_minutes the appointment has no reminder.
        """
        return self._call(
            self._create_event,
            subject,
            start,
            end,
            description,
            location,
            categories,
            show_as,
            reminder_minutes,
        )

    def _create_event(
        self,
        subject,
        start,
        end,
        description,
        location,
        categories,
        show_as,
        reminder_minutes,
    ) -> str:
        account = self._get_account()
        item = CalendarItem(account=account, folder=account.calendar, subject=subject)
        self._apply(item, start, end, description, location)
        item.categories = list(categories) if categories else None
        item.legacy_free_busy_status = SHOW_AS[show_as]
        item.reminder_is_set = reminder_minutes is not None
        item.reminder_minutes_before_start = reminder_minutes or 0
        item.save(send_meeting_invitations="SendToNone")
        return item.id

    def patch_event(self, item_id: str, changes: dict) -> None:
        """Change only the given fields of an own appointment. Meetings are refused.

        Keys: subject, description, location, categories, start + end (together).
        """
        self._call(self._patch_event, item_id, changes)

    def _patch_event(self, item_id: str, changes: dict) -> None:
        item = self._fetch_editable(item_id)
        fields: list[str] = []
        if "subject" in changes:
            item.subject = changes["subject"]
            fields.append("subject")
        if "description" in changes:
            item.body = changes["description"] or None
            fields.append("body")
        if "location" in changes:
            item.location = changes["location"] or None
            fields.append("location")
        if "categories" in changes:
            item.categories = list(changes["categories"]) or None
            fields.append("categories")
        if "start" in changes:
            start, end = changes["start"], changes["end"]
            if isinstance(start, dt.datetime):
                item.start = self._ews_datetime(start)
                item.end = self._ews_datetime(end)
                item.is_all_day = False
            else:
                # All-day (dates, end exclusive): local midnight to midnight, as in _apply().
                item.start = EWSDateTime(start.year, start.month, start.day, tzinfo=self._tz)
                item.end = EWSDateTime(end.year, end.month, end.day, tzinfo=self._tz)
                item.is_all_day = True
            fields += ["start", "end", "is_all_day"]
        if fields:
            item.save(update_fields=fields, send_meeting_invitations="SendToNone")

    def update_event(
        self,
        item_id: str,
        subject: str,
        start: dt.date | dt.datetime,
        end: dt.date | dt.datetime,
        description: str | None,
        location: str | None,
    ) -> None:
        """Change an own appointment. Meetings are refused."""
        self._call(
            self._update_event, item_id, subject, start, end, description, location
        )

    def _update_event(self, item_id, subject, start, end, description, location):
        item = self._fetch_editable(item_id)
        item.subject = subject
        self._apply(item, start, end, description, location)
        item.save(
            update_fields=["subject", "start", "end", "is_all_day", "body", "location"],
            send_meeting_invitations="SendToNone",
        )

    def delete_event(self, item_id: str) -> None:
        """Delete an own appointment (a single occurrence for series). Meetings are refused."""
        self._call(self._delete_event, item_id)

    def _delete_event(self, item_id: str) -> None:
        item = self._fetch_editable(item_id)
        item.delete(send_meeting_cancellations="SendToNone")

    def _fetch_editable(self, item_id: str) -> CalendarItem:
        account = self._get_account()
        item = next(iter(account.fetch(ids=[(item_id, None)])))
        if isinstance(item, Exception):
            raise item
        if item.is_meeting:
            raise EwsNotEditableError(item.subject or item_id)
        return item

    def _apply(self, item, start, end, description, location) -> None:
        all_day = not isinstance(start, dt.datetime)
        if all_day:
            # EWS stores all-day events as local midnight to midnight.
            item.start = EWSDateTime(start.year, start.month, start.day, tzinfo=self._tz)
            item.end = EWSDateTime(end.year, end.month, end.day, tzinfo=self._tz)
        else:
            item.start = self._ews_datetime(start)
            item.end = self._ews_datetime(end)
        item.is_all_day = all_day
        item.body = description or None
        item.location = location or None

    def _ews_datetime(self, value: dt.datetime) -> EWSDateTime:
        zone = ZoneInfo(self._tz.key)
        if value.tzinfo is None:
            value = value.replace(tzinfo=zone)
        # Convert with a plain ZoneInfo: astimezone(EWSTimeZone) already returns
        # an EWSDateTime, which from_datetime() rejects.
        local = dt.datetime.fromtimestamp(value.timestamp(), tz=zone)
        return EWSDateTime.from_datetime(local)
