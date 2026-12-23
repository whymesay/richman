"""Application-local integrations. Only the named options below are writable from the UI."""

from collections.abc import Collection, Mapping
from os import getenv
import shlex
from typing import Literal

import httpx
from pydantic import BaseModel, Field, SecretStr, TypeAdapter

from .aihot import parse_queries
from .cloud import DEFAULT_MODEL
from .credentials import CredentialStore
from .notifications import research_report_base_url, validate_notification_urls
from .research_model import DEFAULT_TIMEOUT, LocalResearchModel
from .research_models import ConditionId, Input, PolymarketAssociation
from .research_sources import validate_source_setting
from .research_store import ResearchConflict


_DEPLOYMENT = {
    "localModelUrl": "RICHMAN_LOCAL_MODEL_URL",
    "localModel": "RICHMAN_LOCAL_MODEL",
    "localModelReviewer": "RICHMAN_LOCAL_REVIEW_MODEL",
    "localModelTimeoutSeconds": "RICHMAN_LOCAL_MODEL_TIMEOUT_SECONDS",
    "localModelMaxTokens": "RICHMAN_LOCAL_MODEL_MAX_TOKENS",
    "openaiModel": "OPENAI_MODEL",
    "secUserAgent": "RICHMAN_SEC_USER_AGENT",
    "secCiks": "RICHMAN_SEC_CIKS",
    "researchRss": "RICHMAN_RESEARCH_RSS",
    "researchInstruments": "RICHMAN_RESEARCH_INSTRUMENTS",
    "researchPolymarketCondition": "RICHMAN_RESEARCH_POLYMARKET_CONDITION",
    "researchPolymarketAssociations": "RICHMAN_RESEARCH_POLYMARKET_ASSOCIATIONS",
    "researchNotificationUrls": "RICHMAN_RESEARCH_NOTIFICATION_URLS",
    "briefNotificationUrls": "RICHMAN_BRIEF_NOTIFICATION_URLS",
    "researchAppUrl": "RICHMAN_RESEARCH_APP_URL",
    "polymarketWebhookUrl": "RICHMAN_POLYMARKET_WEBHOOK_URL",
}
_SWITCHES = {
    "researchAuto": "RICHMAN_RESEARCH_AUTO",
    "equityDirectory": "RICHMAN_EQUITY_DIRECTORY",
    "companyAgent": "RICHMAN_COMPANY_AGENT",
    "radarEnabled": "RICHMAN_RADAR_ENABLED",
    "aihotEnabled": "aihotEnabled",
    "newsArchiveEnabled": "newsArchiveEnabled",
    "quoteAlertsEnabled": "quoteAlertsEnabled",
    "claudeEnabled": "RICHMAN_CLAUDE_ENABLED",
}
_VARIABLES = _DEPLOYMENT | _SWITCHES | {
    "aihotQueries": "RICHMAN_AIHOT_QUERIES",
    "newsDailyLimit": "newsDailyLimit",
    "newsIntervalSeconds": "newsIntervalSeconds",
    "researchDerivatives": "RICHMAN_RESEARCH_DERIVATIVES",
    "claudeProfile": "RICHMAN_CLAUDE_PROFILE",
    "claudeModel": "RICHMAN_CLAUDE_MODEL",
    "claudeAcpCommand": "RICHMAN_CLAUDE_ACP_COMMAND",
    "claudeAcpArgs": "RICHMAN_CLAUDE_ACP_ARGS",
}
_SECRETS = {"researchNotificationUrls", "briefNotificationUrls", "polymarketWebhookUrl"}
# Legacy deployment inputs can contain private links or contact details, even if malformed.
_HIDE_ENV = {"localModelUrl", "researchRss", "secUserAgent", "researchAppUrl"}
_ASSOCIATIONS = TypeAdapter(dict[ConditionId, PolymarketAssociation])


class InvalidIntegration(ValueError):
    """An input error with a stable field code, never the submitted value."""


class IntegrationField(BaseModel):
    env: str
    value: str | None
    source: Literal["default", "settings", "environment"]
    secret: bool


class IntegrationView(BaseModel):
    revision: str
    fields: dict[str, IntegrationField]


class IntegrationEdit(Input):
    revision: str = Field(min_length=1, max_length=64)
    changes: dict[str, SecretStr | None] = Field(
        min_length=1, max_length=len(_VARIABLES),
        description="Only submit changed fields. Null restores the default. Omit unchanged secrets.",
    )


def associations_for(config: Mapping[str, str], instruments: Collection[str]) -> dict[str, PolymarketAssociation]:
    try:
        result = _ASSOCIATIONS.validate_json(config.get("RICHMAN_RESEARCH_POLYMARKET_ASSOCIATIONS") or "{}")
    except ValueError:
        raise ValueError("Invalid RICHMAN_RESEARCH_POLYMARKET_ASSOCIATIONS") from None
    if any(asset not in instruments for item in result.values() for asset in item.instruments):
        raise ValueError("RICHMAN_RESEARCH_POLYMARKET_ASSOCIATIONS contains an unknown instrument ID")
    return result


def _validate(key: str, value: str, config: dict[str, str], instruments: Collection[str]) -> None:
    if not value or len(value) > 65_536 or "\x00" in value:
        raise ValueError
    if key in _SWITCHES:
        if value not in ("0", "1"):
            raise ValueError
    elif key == "claudeProfile":
        if value not in ("direct", "local_gateway"):
            raise ValueError
    elif key in ("claudeAcpCommand", "claudeAcpArgs"):
        if len(value) > 4096 or not value.isprintable():
            raise ValueError
        if key == "claudeAcpArgs":
            shlex.split(value)
    elif key in ("openaiModel", "localModel", "localModelReviewer", "claudeModel"):
        if len(value) > 120 or not value.isprintable():
            raise ValueError
    elif key in ("secUserAgent", "secCiks", "researchRss"):
        validate_source_setting(_VARIABLES[key], value)
    elif key in ("newsDailyLimit", "newsIntervalSeconds"):
        low, high = (1, 5000) if key == "newsDailyLimit" else (3, 3600)
        if not value.isascii() or not value.isdecimal() or not low <= int(value) <= high:
            raise ValueError
    elif key == "aihotQueries":
        if any(asset not in instruments for asset in parse_queries(value)):
            raise ValueError
    elif key == "researchInstruments":
        assets = [item.strip() for item in value.split(",")]
        if any(item not in instruments for item in assets) or len(assets) != len(set(assets)):
            raise ValueError
    elif key == "researchDerivatives":
        if value != "binance":
            raise ValueError
    elif key == "researchPolymarketCondition":
        TypeAdapter(ConditionId).validate_python(value)
    elif key == "researchPolymarketAssociations":
        associations_for(config, instruments)
    elif key in ("briefNotificationUrls", "researchNotificationUrls"):
        validate_notification_urls(value)
    elif key == "researchAppUrl":
        research_report_base_url(config)
    elif key == "polymarketWebhookUrl":
        url = httpx.URL(value)
        if (url.scheme not in ("http", "https") or not url.host or url.userinfo or url.fragment
                or url.port is not None and not 1 <= url.port <= 65535 or "\\" in value
                or not value.isprintable() or any(char.isspace() for char in value)):
            raise ValueError


def _validate_pairs(changed: Collection[str], config: dict[str, str]) -> None:
    if any(key.startswith("localModel") for key in changed):
        _, error = LocalResearchModel.from_settings(config=config)
        if error:
            key = next(key for key, variable in _VARIABLES.items() if variable == error)
            raise InvalidIntegration(f"invalid_{key}")


class Integrations:
    def __init__(self, credentials: CredentialStore, *, automatic: bool = True):
        self._store = credentials
        self._environment = {name: value for name in _DEPLOYMENT.values() if (value := getenv(name, "").strip())}
        self._defaults = {
            "localModelTimeoutSeconds": f"{DEFAULT_TIMEOUT:g}",
            "openaiModel": DEFAULT_MODEL, "researchAppUrl": research_report_base_url({}),
            "researchAuto": "1" if automatic else "0", "equityDirectory": "1",
            "companyAgent": "0", "radarEnabled": "0", "aihotEnabled": "0", "claudeEnabled": "0",
            "quoteAlertsEnabled": "0", "newsArchiveEnabled": "0", "newsDailyLimit": "200", "newsIntervalSeconds": "15",
            "claudeProfile": "direct",
        }
        self._reload()

    def _reload(self) -> None:
        self._revision, self._saved = self._store.integrations()
        self.values = self._saved | self._environment

    @property
    def directory_enabled(self) -> bool:
        return self.values.get(_VARIABLES["equityDirectory"], self._defaults["equityDirectory"]) == "1"

    def view(self, default_assets: list[str]) -> IntegrationView:
        fields = {}
        for key, name in _VARIABLES.items():
            locked = name in self._environment
            hidden = key in _SECRETS or (locked and key in _HIDE_ENV)
            value = self.values.get(name, self._defaults.get(key))
            if key == "researchInstruments" and value is None:
                value = ",".join(default_assets)
            if key in _SWITCHES:
                value = "1" if value == "1" else "0"
            if key == "claudeProfile":
                value = value if value in ("direct", "local_gateway") else "direct"
            if key == "researchDerivatives":
                value = "binance" if value == "binance" else None
            fields[key] = IntegrationField(
                env=_DEPLOYMENT.get(key, ""), secret=key in _SECRETS,
                source="environment" if locked else "settings" if name in self._saved else "default",
                value=None if hidden else value,
            )
        return IntegrationView(revision=self._revision, fields=fields)

    def save(self, edit: IntegrationEdit, instruments: Collection[str]) -> None:
        if edit.revision != self._revision:
            raise ResearchConflict("integrations_changed")
        if not edit.changes.keys() <= _VARIABLES.keys():
            raise InvalidIntegration("invalid_integration")
        saved = self._saved.copy()
        for key, change in edit.changes.items():
            name = _VARIABLES[key]
            if name in self._environment:
                raise ResearchConflict("integration_locked")
            if change is None:
                saved.pop(name, None)
            else:
                saved[name] = change.get_secret_value().strip()
        values = saved | self._environment
        for key, change in edit.changes.items():
            if change is not None:
                try:
                    _validate(key, values[_VARIABLES[key]], values, instruments)
                except (ValueError, httpx.InvalidURL):
                    raise InvalidIntegration(f"invalid_{key}") from None
        _validate_pairs(edit.changes.keys(), values)
        revision = self._store.save_integrations(self._revision, saved)
        if revision is None:
            self._reload()
            raise ResearchConflict("integrations_changed")
        self._revision, self._saved, self.values = revision, saved, values
