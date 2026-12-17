#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""NetBox charm entrypoint."""

import secrets
from collections.abc import Generator

import ops
import paas_charm.django
from charms.redis_k8s.v0.redis import RedisRelationCharmEvents
from paas_charm._gunicorn.webserver import GunicornWebserver
from paas_charm._gunicorn.wsgi_app import WsgiApp
from paas_charm.app import App, WorkloadConfig
from paas_charm.charm_state import CharmState
from paas_charm.database_migration import DatabaseMigration

from relations import CertificatesRelation, RedisRelation
from token_peppers import (
    PEPPER_NOTIFICATION_PEER_KEY,
    TOKEN_PEPPER_CONFIG_OPTION,
    TokenPepperStorage,
)


class NetboxWsgiApp(WsgiApp):
    """NetBox WSGI application that includes the API token pepper."""

    def __init__(
        self,
        *,
        container: ops.Container,
        charm_state: CharmState,
        workload_config: WorkloadConfig,
        database_migration: DatabaseMigration,
        webserver: GunicornWebserver,
        token_pepper: TokenPepperStorage,
    ) -> None:
        """Initialize the NetBox WSGI application.

        Args:
            container: Workload container.
            charm_state: Current charm state.
            workload_config: Workload configuration.
            database_migration: Database migration manager.
            webserver: Gunicorn webserver manager.
            token_pepper: API token pepper storage.
        """
        self._token_pepper = token_pepper
        super().__init__(
            container=container,
            charm_state=charm_state,
            workload_config=workload_config,
            database_migration=database_migration,
            webserver=webserver,
        )

    def gen_environment(self) -> dict[str, str]:
        """Generate the workload environment including the API token pepper.

        Returns:
            The final workload environment.
        """
        environment = super().gen_environment()
        environment.update(self._token_pepper.get_environment())
        return environment


class NetboxCharm(paas_charm.django.Charm):
    """NetBox service with custom certificate trust and legacy Redis integration."""

    on = RedisRelationCharmEvents()  # type: ignore[assignment]
    custom_relations = [CertificatesRelation, RedisRelation]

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

    def _create_app(self) -> App:
        """Create the NetBox WSGI application.

        Returns:
            A new NetBox WSGI application instance.
        """
        charm_state = self._create_charm_state()
        webserver = GunicornWebserver(
            webserver_config=self.create_webserver_config(),
            workload_config=self._workload_config,
            container=self.unit.get_container(self._workload_config.container_name),
        )
        return NetboxWsgiApp(
            container=self._container,
            charm_state=charm_state,
            workload_config=self._workload_config,
            database_migration=self._database_migration,
            webserver=webserver,
            token_pepper=self._token_pepper,
        )

    def _notify_pepper_changed(self) -> None:
        """Publish a non-sensitive peer change notification."""
        if not self.unit.is_leader():
            return
        relation = self.model.get_relation("peers")
        if relation is None:
            return
        relation.data[self.app][PEPPER_NOTIFICATION_PEER_KEY] = secrets.token_hex(8)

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
        except RuntimeError:
            event.fail("charm is still initializing")
            return
        except (ValueError, ops.ModelError) as exc:
            event.fail(str(exc))
            return

        container = self.unit.get_container(self._workload_config.container_name)
        if not container.can_connect():
            event.fail("app container is not ready")
            return
        service_name = self._workload_config.service_name
        try:
            services = container.get_services(service_name)
            if service_name in services and services[service_name].is_running():
                container.stop(service_name)
            self._token_pepper.rotate()
            self._notify_pepper_changed()
        except (ValueError, RuntimeError, ops.ModelError) as exc:
            event.fail(str(exc))
            return
        finally:
            self._reconcile()
        event.set_results(
            {
                "status": "success",
                "warning": "Existing v2 API tokens are no longer valid.",
            }
        )

    def _missing_custom_relations(self) -> Generator[str, None, None]:
        """Report Valkey, the default cache, when no cache integration is present.

        Yields:
            Names of the missing required integrations.
        """
        for name in super()._missing_custom_relations():
            yield "valkey" if name == RedisRelation.relation_name else name


if __name__ == "__main__":
    ops.main(NetboxCharm)
