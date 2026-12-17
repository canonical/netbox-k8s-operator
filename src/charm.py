#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""NetBox charm entrypoint."""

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
from token_peppers import TokenPeppers


class NetboxWsgiApp(WsgiApp):
    """NetBox WSGI application that includes the charm-managed API token peppers."""

    def __init__(
        self,
        *,
        container: ops.Container,
        charm_state: CharmState,
        workload_config: WorkloadConfig,
        database_migration: DatabaseMigration,
        webserver: GunicornWebserver,
        token_peppers: TokenPeppers,
    ) -> None:
        """Initialize the NetBox WSGI application.

        Args:
            container: Workload container.
            charm_state: Current charm state.
            workload_config: Workload configuration.
            database_migration: Database migration manager.
            webserver: Gunicorn webserver manager.
            token_peppers: Charm-managed API token peppers.
        """
        super().__init__(
            container=container,
            charm_state=charm_state,
            workload_config=workload_config,
            database_migration=database_migration,
            webserver=webserver,
        )
        self._token_peppers = token_peppers

    def gen_environment(self) -> dict[str, str]:
        """Generate the workload environment including API token peppers.

        Returns:
            The final workload environment.
        """
        environment = super().gen_environment()
        environment.update(self._token_peppers.get_environment())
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
        self._token_peppers = TokenPeppers(self)  # pylint: disable=protected-access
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
            token_peppers=self._token_peppers,
        )

    def is_ready(self) -> bool:
        """Check that the charm and its API token pepper secret are ready.

        Returns:
            True if the charm is ready to start the workload application.
        """
        self._token_peppers.initialize()
        if not self._token_peppers.is_ready:
            self.update_app_and_unit_status(
                ops.WaitingStatus("Waiting for API token pepper creation")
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
        if not self._token_peppers.is_ready:
            event.fail("charm is still initializing")
            return
        try:
            pepper_id = self._token_peppers.rotate()
        except ValueError as exc:
            event.fail(str(exc))
            return
        event.set_results({"status": "success", "pepper-id": str(pepper_id)})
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
