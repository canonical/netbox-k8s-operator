# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Manage the NetBox API token pepper stored in a Juju secret."""

import secrets
from collections.abc import Mapping

import ops

TOKEN_PEPPER_SECRET_LABEL = "api-token-pepper"
TOKEN_PEPPER_CONFIG_OPTION = "api-token-pepper"
TOKEN_PEPPER_SECRET_KEY = "value"
PEPPER_NOTIFICATION_PEER_KEY = "api-token-pepper-notification"
MIN_PEPPER_LENGTH = 50


class TokenPepperError(Exception):
    """Base exception for API token pepper errors."""


class PepperNotInitializedError(TokenPepperError):
    """Raised when the generated pepper secret has not been created yet."""


class InvalidPepperError(TokenPepperError, ValueError):
    """Raised when pepper secret content or access is invalid.

    Subclasses ``ValueError`` so it is also accepted by Pydantic field validators.
    """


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
        InvalidPepperError: If the secret content is malformed or the pepper is invalid.
    """
    if TOKEN_PEPPER_SECRET_KEY not in content:
        raise InvalidPepperError(f"{name} missing 'value' key in the secret content")
    if len(content) > 1:
        raise InvalidPepperError(f"{name} secret contains multiple values")
    pepper = content[TOKEN_PEPPER_SECRET_KEY]
    if not isinstance(pepper, str) or len(pepper) < MIN_PEPPER_LENGTH:
        raise InvalidPepperError(
            f"{name} secret value must be at least {MIN_PEPPER_LENGTH} characters"
        )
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
        # Cache the value written by rotate() within the same hook, since a secret
        # owner cannot rely on immediately reading back its own just-written content.
        self._cached_pepper: str | None = None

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

    def _get_configured_secret(self, secret_id: str) -> ops.Secret:
        """Return the configured user-owned secret.

        Args:
            secret_id: The configured Juju secret ID.

        Returns:
            The user-owned secret.

        Raises:
            InvalidPepperError: If the secret cannot be accessed, for example because
                it has not been granted to the application.
        """
        try:
            return self._charm.model.get_secret(id=secret_id)
        except ops.ModelError as exc:
            raise InvalidPepperError(
                f"unable to access {TOKEN_PEPPER_CONFIG_OPTION} secret: {exc}"
            ) from exc

    def initialize(self) -> bool:
        """Create the charm-generated pepper secret if it does not exist.

        Only the leader unit creates the secret. When a user-owned pepper secret is
        configured, the configured secret must be valid before the generated one (if
        any) is removed, so a bad configuration never discards a working pepper.

        Returns:
            True if a new generated secret was created, False otherwise.

        Raises:
            InvalidPepperError: If a configured secret is set but invalid or
                inaccessible. The generated secret, if any, is left untouched.
        """
        if not self._charm.unit.is_leader():
            return False
        if self.uses_configured_secret:
            self.get_pepper()  # Validate before removing the generated secret.
            secret = self._get_generated_secret()
            if secret is not None:
                secret.remove_all_revisions()
            return False
        if self._get_generated_secret() is not None:
            return False
        self._charm.app.add_secret({TOKEN_PEPPER_SECRET_KEY: generate_pepper()}, label=self._label)
        return True

    def get_pepper(self) -> str:
        """Return the configured API token pepper.

        Returns:
            The current pepper value.

        Raises:
            PepperNotInitializedError: If the charm-generated secret has not been
                created yet.
            InvalidPepperError: If configured or generated secret content is invalid.
        """
        if self._cached_pepper is not None:
            return self._cached_pepper

        secret_id = self._configured_secret_id()
        if secret_id is not None:
            secret = self._get_configured_secret(secret_id)
            return parse_secret_value(secret.get_content(refresh=True), TOKEN_PEPPER_CONFIG_OPTION)

        secret = self._get_generated_secret()
        if secret is None:
            raise PepperNotInitializedError("API token pepper secret is not initialized")
        return parse_secret_value(secret.get_content(refresh=True), TOKEN_PEPPER_SECRET_LABEL)

    def rotate(self) -> str:
        """Replace the generated pepper value.

        Existing v2 API tokens become invalid because the pepper ID is reused with a
        new value.

        Returns:
            The new pepper value.

        Raises:
            PepperNotInitializedError: If the charm-generated secret has not been
                created yet.
            InvalidPepperError: If a user-owned pepper secret is configured.
        """
        if self.uses_configured_secret:
            raise InvalidPepperError(
                f"{TOKEN_PEPPER_CONFIG_OPTION} is configured from a user-owned secret; "
                "rotate that Juju secret instead"
            )
        secret = self._get_generated_secret()
        if secret is None:
            raise PepperNotInitializedError("API token pepper secret is not initialized")
        new_pepper = generate_pepper()
        secret.set_content({TOKEN_PEPPER_SECRET_KEY: new_pepper})
        self._cached_pepper = new_pepper
        return new_pepper

    def owns_secret(self, secret: ops.Secret) -> bool:
        """Return whether the given secret is the charm-generated pepper secret.

        Args:
            secret: A secret received through a Juju secret event.

        Returns:
            True if the secret is the charm-generated pepper secret.
        """
        return secret.label == self._label
