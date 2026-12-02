"""Constants for the EWS calendar integration."""

from datetime import timedelta

DOMAIN = "ews_calendar"

CONF_SERVER = "server"
CONF_EMAIL = "email"

DEFAULT_NAME = "Exchange"

# How often the upcoming events (entity state) are refreshed.
UPDATE_INTERVAL = timedelta(minutes=5)
# Window loaded for the entity state (current/next event).
UPCOMING_WINDOW = timedelta(days=14)
# Seconds before an EWS request is given up.
REQUEST_TIMEOUT = 30
