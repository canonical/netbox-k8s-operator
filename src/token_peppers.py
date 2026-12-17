# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Manage the NetBox API token pepper stored in a Juju secret."""

import json
import secrets
from collections.abc import Mapping

import ops

API_TOKEN_PEPPERS_ENV = "DJANGO_API_TOKEN_PEPPERS"
TOKEN_PEPPER_SECRET_LABEL = "api-token-pepper"
TOKEN_PEPPER_CONFIG_OPTION = "api-token-pepper"
TOKEN_PEPPER_SECRET_KEY = "value"
PEPPER_NOTIFICATION_PEER_KEY = "api-token-pepper-notification"
MIN_PEPPER_LENGTH = 50
PEPPER_ID = 1


def generate_pepper() -> str:
    """Generate a random NetBox API token pepper.

    Returns:
        A URL-safe random pepper long enough for NetBox's minimum length.
    """
    return secrets.token_urlsafe(64)


def parse_secret_value(content: Mapping[str, str], name: str) -> str:
    """Parse and validate a secret containing a single ``value`` field.

    Args:
        content: Secret content mapping.
        name: Secret or configuration name used in error messages.

    Returns:
        The validated pepper value.

    Raises:
        ValueError: If the secret content is malformed or the pepper is invalid.
    """
    if TOKEN_PEPPER_SECRET_KEY not in content:
        raise ValueError(f"{name} missing 'value' key in the secret content")
    if len(content) > 1:
        raise ValueError(f"{name} secret contains multiple values")
    pepper = content[TOKEN_PEPPER_SECRET_KEY]
    if not isinstance(pepper, str) or len(pepper) < MIN_PEPPER_LENGTH:
        raise ValueError(f"{name} secret value must be at least {MIN_PEPPER_LENGTH} characters")
    return pepper


class TokenPepperStorage(ops.Object):
    """Manage the NetBox API token pepper.

    The pepper can be configured by the operator through a user-owned Juju secret
    referenced by the ``api-token-pepper`` charm configuration option. If it is not
    configured, the leader creates an application-owned secret in the same format as
    the application secret key.
    """

    def __init__(self, charm: ops.CharmBase, label: str = TOKEN_PEPPER_SECRET_LABEL):
        """Initialize the TokenPepperStorage.

        Args:
            charm: The charm that uses the pepper.
            label: The Juju secret label for the charm-generated pepper.
        """
        super().__init__(parent=charm, key=label)
        self._charm = charm
        self._label = label

    def _configured_secret_id(self) -> str | None:
        """Return the configured user-owned secret ID, if any.

        Returns:
            The configured Juju secret ID, or None when the option is unset.
        """
        secret_id = self._charm.config.get(TOKEN_PEPPER_CONFIG_OPTION)
        return str(secret_id) if secret_id else None

    @property
    def uses_configured_secret(self) -> bool:
        """Return whether a user-owned pepper secret is configured.

        Returns:
            True if the configuration option references a secret.
        """
        return self._configured_secret_id() is not None

    def _get_generated_secret(self) -> ops.Secret | None:
        """Return the charm-generated pepper secret if it exists.

        Returns:
            The application secret, or None if it has not been created yet.
        """
        try:
            return self._charm.model.get_secret(label=self._label)
        except ops.SecretNotFoundError:
            return None

    def initialize(self) -> bool:
        """Create the charm-generated pepper secret if it does not exist.

        Only the leader unit creates the secret, and only when no user-owned pepper
        secret is configured. The operation is idempotent.

        Returns:
            True if a new generated secret was created, False otherwise.
        """
        if not self._charm.unit.is_leader():
            return False
        if self.uses_configured_secret:
            secret = self._get_generated_secret()
            if secret is not None:
                secret.remove_all_revisions()
            return False
        if self._get_generated_secret() is not None:
            return False
        self._charm.app.add_secret({TOKEN_PEPPER_SECRET_KEY: generate_pepper()}, label=self._label)
        return True

    @property
    def is_ready(self) -> bool:
        """Return whether the pepper secret is available.

        Returns:
            True if a configured user secret or generated secret exists.
        """
        if self.uses_configured_secret:
            return True
        return self._get_generated_secret() is not None

    def get_pepper(self) -> str:
        """Return the configured API token pepper.

        Returns:
            The current pepper value.

        Raises:
            RuntimeError: If the charm-generated secret has not been created yet.
            ValueError: If configured or generated secret content is invalid.
        """
        secret_id = self._configured_secret_id()
        if secret_id is not None:
            secret = self._charm.model.get_secret(id=secret_id)
            return parse_secret_value(secret.get_content(refresh=True), TOKEN_PEPPER_CONFIG_OPTION)

        secret = self._get_generated_secret()
        if secret is None:
            raise RuntimeError("API token pepper secret is not initialized")
        return parse_secret_value(secret.get_content(refresh=True), TOKEN_PEPPER_SECRET_LABEL)

    def get_environment(self) -> dict[str, str]:
        """Return the workload environment containing the configured pepper.

        Returns:
            Environment variable mapping for the workload.

        Raises:
            RuntimeError: If the pepper secret has not been created yet.
            ValueError: If configured or generated secret content is invalid.
        """
        pepper = self.get_pepper()
        return {
            API_TOKEN_PEPPERS_ENV: json.dumps({str(PEPPER_ID): pepper}),
        }

    def rotate(self) -> None:
        """Replace the generated pepper value.

        Existing v2 API tokens become invalid because the pepper ID is reused with a
        new value.

        Raises:
            RuntimeError: If the charm-generated secret has not been created yet.
            ValueError: If a user-owned pepper secret is configured.
        """
        if self.uses_configured_secret:
            raise ValueError(
                f"{TOKEN_PEPPER_CONFIG_OPTION} is configured from a user-owned secret; "
                "rotate that Juju secret instead"
            )
        secret = self._get_generated_secret()
        if secret is None:
            raise RuntimeError("API token pepper secret is not initialized")
        parse_secret_value(secret.get_content(refresh=True), TOKEN_PEPPER_SECRET_LABEL)
        secret.set_content({TOKEN_PEPPER_SECRET_KEY: generate_pepper()})
