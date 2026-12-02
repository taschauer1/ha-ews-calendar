"""Config flow: server, mailbox, NTLM login."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_NAME, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import create_client
from .api import EwsAuthError, EwsConnectionError, EwsMailboxError
from .const import CONF_EMAIL, CONF_SERVER, DEFAULT_NAME, DOMAIN

_LOGGER = logging.getLogger(__name__)

_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME, default=DEFAULT_NAME): str,
        vol.Required(CONF_SERVER): str,
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): _PASSWORD,
    }
)


def _normalize_server(value: str) -> str:
    """Accept 'host', 'https://host' or the full EWS URL; keep only the host."""
    value = value.strip()
    for prefix in ("https://", "http://"):
        if value.lower().startswith(prefix):
            value = value[len(prefix) :]
    return value.split("/", 1)[0]


class EwsCalendarConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up an Exchange calendar."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """First step: all connection data."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_SERVER: _normalize_server(user_input[CONF_SERVER]),
                CONF_EMAIL: user_input[CONF_EMAIL].strip().lower(),
                CONF_USERNAME: user_input[CONF_USERNAME].strip(),
                CONF_PASSWORD: user_input[CONF_PASSWORD],
            }
            await self.async_set_unique_id(data[CONF_EMAIL], raise_on_progress=False)
            self._abort_if_unique_id_configured()
            if (error := await self._test(data)) is None:
                return self.async_create_entry(
                    title=user_input[CONF_NAME].strip() or DEFAULT_NAME, data=data
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_SCHEMA,
                {k: v for k, v in (user_input or {}).items() if k != CONF_PASSWORD},
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Password rejected - ask for a new one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter the new password."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            if (error := await self._test(data)) is None:
                return self.async_update_reload_and_abort(entry, data=data)
            errors["base"] = error

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): _PASSWORD}),
            description_placeholders={CONF_USERNAME: entry.data[CONF_USERNAME]},
            errors=errors,
        )

    async def _test(self, data: dict[str, Any]) -> str | None:
        client = create_client(self.hass, data)
        try:
            await self.hass.async_add_executor_job(client.test)
        except EwsAuthError:
            return "invalid_auth"
        except EwsMailboxError:
            return "invalid_mailbox"
        except EwsConnectionError as err:
            _LOGGER.warning("EWS-Verbindung fehlgeschlagen: %s", err)
            return "cannot_connect"
        except Exception:
            _LOGGER.exception("Unerwarteter Fehler beim EWS-Test")
            return "unknown"
        finally:
            await self.hass.async_add_executor_job(client.close)
        return None
