#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""NetBox charm entrypoint."""

import logging
import secrets
import typing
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
    InvalidPepperError,
    PepperNotInitializedError,
    TokenPepperStorage,
    parse_secret_value,
)

logger = logging.getLogger(__name__)


class NetboxDjangoConfig(DjangoConfig):
    """Django framework configuration with API token pepper support."""

    api_token_pepper: str | None = Field(alias=TOKEN_PEPPER_CONFIG_OPTION, default=None)

    @field_validator("api_token_pepper", mode="before")
    @classmethod
    def resolve_api_token_pepper(cls, value: object) -> str | None:
        """Resolve a secret-typed configuration value into the pepper string.

        Args:
            value: Raw configuration value from Juju. Secret-typed configuration
                options always arrive as either None or the secret content mapping.

        Returns:
            The validated pepper, or None when unset.
        """
        if value is None:
            return None
        # Secret-typed configuration options always resolve to the secret content
        # mapping by the time they reach here; see PaasCharm._resolve_charm_config().
        return parse_secret_value(
            typing.cast(Mapping[str, str], value), TOKEN_PEPPER_CONFIG_OPTION
        )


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
        self.framework.observe(self.on.secret_remove, self._on_secret_remove)

    def _notify_pepper_changed(self) -> None:
        """Publish a non-sensitive peer change notification.

        Both call sites already run only on the leader, after a successful pepper
        change, so this does not repeat that check.
        """
        relation = self.model.get_relation("peers")
        if relation is None:
            return
        relation.data[self.app][PEPPER_NOTIFICATION_PEER_KEY] = secrets.token_hex(8)

    def get_framework_config(self) -> NetboxDjangoConfig:
        """Return framework configuration including the API token pepper.

        If the pepper is not yet available, the field is left unset here; `is_ready()`
        is responsible for blocking the workload until it is.

        Returns:
            The framework configuration.
        """
        # framework_config_class is set to NetboxDjangoConfig, so this can be downcast.
        config = typing.cast(NetboxDjangoConfig, super().get_framework_config())
        if config.api_token_pepper is None:
            try:
                config.api_token_pepper = self._token_pepper.get_pepper()
            except (PepperNotInitializedError, InvalidPepperError):
                pass
        return config

    def _ensure_api_token_pepper(self) -> None:
        """Create the leader's generated pepper secret and notify peers if needed."""
        if not self.unit.is_leader():
            return
        try:
            created = self._token_pepper.initialize()
        except InvalidPepperError:
            # A configured secret is invalid or not yet granted. Leave any existing
            # generated secret untouched; is_ready() reports the problem.
            return
        if created:
            self._notify_pepper_changed()

    def _reconcile(self, rerun_migrations: bool = False) -> None:
        """Ensure the API token pepper exists before the usual reconcile logic.

        Args:
            rerun_migrations: whether it is necessary to run the migrations again.
        """
        self._ensure_api_token_pepper()
        super()._reconcile(rerun_migrations=rerun_migrations)

    def is_ready(self) -> bool:
        """Check that the charm and its API token pepper are ready.

        Returns:
            True if the charm is ready to start the workload application.
        """
        try:
            self._token_pepper.get_pepper()
        except PepperNotInitializedError:
            self.update_app_and_unit_status(
                ops.WaitingStatus("Waiting for API token pepper creation")
            )
            return False
        except InvalidPepperError as exc:
            self.update_app_and_unit_status(
                ops.BlockedStatus(f"Invalid API token pepper configuration: {exc}")
            )
            return False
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
        try:
            self._token_pepper.rotate()
        except PepperNotInitializedError:
            event.fail("charm is still initializing")
            return
        except InvalidPepperError as exc:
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

    def _on_secret_remove(self, event: ops.SecretRemoveEvent) -> None:
        """Remove old pepper secret revisions once Juju no longer needs them.

        Args:
            event: The secret-remove event.
        """
        if self._token_pepper.owns_secret(event.secret):
            event.remove_revision()

    def _missing_custom_relations(self) -> Generator[str, None, None]:
        """Report Valkey, the default cache, when no cache integration is present.

        Yields:
            Names of the missing required integrations.
        """
        for name in super()._missing_custom_relations():
            yield "valkey" if name == RedisRelation.relation_name else name


if __name__ == "__main__":
    ops.main(NetboxCharm)
