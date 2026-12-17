#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""NetBox charm entrypoint."""

import secrets
from collections.abc import Generator, Mapping

import ops
import paas_charm.django
from charms.redis_k8s.v0.redis import RedisRelationCharmEvents
from paas_charm.django.charm import DjangoConfig
from pydantic import Field, field_validator

from relations import CertificatesRelation, RedisRelation
from token_peppers import (
    PEPPER_NOTIFICATION_PEER_KEY,
    TOKEN_PEPPER_CONFIG_OPTION,
    TOKEN_PEPPER_SECRET_KEY,
    TokenPepperStorage,
    parse_secret_value,
)


class NetboxDjangoConfig(DjangoConfig):
    """Django framework configuration with API token pepper support."""

    api_token_pepper: str | None = Field(alias=TOKEN_PEPPER_CONFIG_OPTION, default=None)

    @field_validator("api_token_pepper", mode="before")
    @classmethod
    def resolve_api_token_pepper(cls, value: object) -> str | None:
        """Resolve a secret-typed configuration value into the pepper string.

        Args:
            value: Raw configuration value from Juju.

        Returns:
            The validated pepper, or None when unset.

        Raises:
            ValueError: If the configuration value is malformed.
        """
        if value is None:
            return None
        if isinstance(value, Mapping):
            return parse_secret_value(value, TOKEN_PEPPER_CONFIG_OPTION)
        if isinstance(value, str):
            return parse_secret_value({TOKEN_PEPPER_SECRET_KEY: value}, TOKEN_PEPPER_CONFIG_OPTION)
        raise ValueError(f"invalid {TOKEN_PEPPER_CONFIG_OPTION} configuration")


class NetboxCharm(paas_charm.django.Charm):
    """NetBox service with custom certificate trust and legacy Redis integration."""

    on = RedisRelationCharmEvents()  # type: ignore[assignment]
    custom_relations = [CertificatesRelation, RedisRelation]
    framework_config_class = NetboxDjangoConfig

    def __init__(self, framework: ops.Framework) -> None:
        """Initialize the NetBox charm.

        Args:
            framework: Operator framework.
        """
        super().__init__(framework)
        self._token_pepper = TokenPepperStorage(self)
        self.framework.observe(
            self.on.rotate_api_token_pepper_action,
            self._on_rotate_api_token_pepper_action,
        )

    def _notify_pepper_changed(self) -> None:
        """Publish a non-sensitive peer change notification."""
        if not self.unit.is_leader():
            return
        relation = self.model.get_relation("peers")
        if relation is None:
            return
        relation.data[self.app][PEPPER_NOTIFICATION_PEER_KEY] = secrets.token_hex(8)

    def get_framework_config(self) -> NetboxDjangoConfig:
        """Return framework configuration including the API token pepper.

        Returns:
            The framework configuration.
        """
        config = super().get_framework_config()
        if not isinstance(config, NetboxDjangoConfig):
            raise TypeError("unexpected framework configuration type")
        if config.api_token_pepper is None:
            config.api_token_pepper = self._token_pepper.get_pepper()
        return config

    def is_ready(self) -> bool:
        """Check that the charm and its API token pepper are ready.

        Returns:
            True if the charm is ready to start the workload application.
        """
        created = self._token_pepper.initialize()
        try:
            self._token_pepper.get_pepper()
        except RuntimeError:
            self.update_app_and_unit_status(
                ops.WaitingStatus("Waiting for API token pepper creation")
            )
            return False
        except (ValueError, ops.ModelError) as exc:
            self.update_app_and_unit_status(
                ops.BlockedStatus(f"Invalid API token pepper configuration: {exc}")
            )
            return False
        if created:
            self._notify_pepper_changed()
        return super().is_ready()

    def _on_rotate_api_token_pepper_action(self, event: ops.ActionEvent) -> None:
        """Handle the rotate-api-token-pepper action.

        Args:
            event: The action event that triggered this callback.
        """
        if not self.unit.is_leader():
            event.fail("only leader unit can rotate API token pepper")
            return
        if not event.params.get("confirm"):
            event.fail(
                "rotating the API token pepper invalidates all existing v2 API tokens; "
                "rerun with confirm=true"
            )
            return
        if self._token_pepper.uses_configured_secret:
            event.fail(
                f"{TOKEN_PEPPER_CONFIG_OPTION} uses a user-owned secret; "
                "rotate that Juju secret instead"
            )
            return
        try:
            self._token_pepper.get_pepper()
            self._token_pepper.rotate()
        except RuntimeError:
            event.fail("charm is still initializing")
            return
        except (ValueError, ops.ModelError) as exc:
            event.fail(str(exc))
            return
        self._notify_pepper_changed()
        event.set_results(
            {
                "status": "success",
                "warning": "Existing v2 API tokens are no longer valid.",
            }
        )
        self._reconcile()

    def _missing_custom_relations(self) -> Generator[str, None, None]:
        """Report Valkey, the default cache, when no cache integration is present.

        Yields:
            Names of the missing required integrations.
        """
        for name in super()._missing_custom_relations():
            yield "valkey" if name == RedisRelation.relation_name else name


if __name__ == "__main__":
    ops.main(NetboxCharm)
