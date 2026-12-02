# Exchange Calendar (EWS) for Home Assistant

Custom integration that shows the default calendar of an **on-premises Exchange** mailbox
(Exchange 2013-2019 / Subscription Edition) as a Home Assistant calendar entity, using
Exchange Web Services with NTLM login ([exchangelib](https://github.com/ecederstrand/exchangelib)).

Exchange Online is not supported (Microsoft is retiring EWS there; use a Graph-based integration).

## Features

- Calendar entity with current/next event (state refreshed every 5 minutes, 14 days ahead).
- Calendar view and `calendar.get_events` with description and location; recurring series are expanded.
- Create, change and delete **own appointments without attendees** (from the calendar UI or
  `calendar.create_event`). Meetings with attendees are refused and must be changed in Outlook.
  For recurring series, changes apply to the single occurrence; new recurring events are not supported.
- Re-authentication when the password changes. After a rejected login the integration stops polling
  until the new password is entered, so it cannot lock the account.

## Services

The core calendar services know neither Outlook categories nor free/busy and do not return uids, so
automations cannot reliably find "their" events again. The integration adds:

| Service | Purpose |
|---|---|
| `ews_calendar.get_events` | Events in a range (`start_date_time`, `end_date_time`), optionally only one `category`. Response `events`: `uid`, `summary`, `start`, `end`, `all_day`, `description`, `location`, `categories`. |
| `ews_calendar.create_event` | Appointment without attendees with `categories`, `show_as` (busy, free, tentative, oof, working_elsewhere; default busy) and `reminder_minutes` (omitted = no reminder). Times as `start_date_time` + `end_date_time`, or `start_date` + `end_date` for an all-day event (end exclusive). Response: `uid`. |
| `ews_calendar.update_event` | Changes only the given fields of an own appointment found by `uid` (`summary`, `description`, `location`, `categories`, `start_date_time` + `end_date_time` or `start_date` + `end_date`). The time stays unless given. Meetings are refused. |
| `ews_calendar.delete_event` | Deletes an own appointment found by `uid` (one occurrence for series). Meetings are refused. |

Category colors come from the mailbox's category list (create the category once in Outlook); a name
that is not in the list is stored but shown without color.

```yaml
action: ews_calendar.get_events
data:
  entity_id: calendar.work
  start_date_time: "{{ today_at() }}"
  end_date_time: "{{ today_at() + timedelta(days=14) }}"
  category: Canteen
response_variable: work
```

## Installation

HACS: add this repository as a custom repository (type *Integration*), install, restart.
Manual: copy `custom_components/ews_calendar` to `/config/custom_components/` and restart.

Then *Settings > Devices & services > Add integration > Exchange Calendar (EWS)*:

| Field | Example |
|---|---|
| Name | `Work` (entity becomes `calendar.work`) |
| Exchange server | `mail.example.org` (host of `https://<host>/EWS/Exchange.asmx`) |
| Mailbox | `jane.doe@example.org` |
| Username | `EXAMPLE\jdoe` or `jdoe@example.org` |
| Password | stored in `/config/.storage` (plain text, like every HA integration) |

## Troubleshooting

```yaml
logger:
  logs:
    custom_components.ews_calendar: debug
    exchangelib: info
```
