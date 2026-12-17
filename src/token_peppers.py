# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Manage NetBox API token peppers stored in a Juju application-owned secret."""

import json
import secrets
from collections.abc import Mapping

import ops

API_TOKEN_PEPPERS_ENV = "DJANGO_API_TOKEN_PEPPERS"
TOKEN_PEPPERS_SECRET_LABEL = "api-token-peppers"
MIN_PEPPER_LENGTH = 50
PEPPER_SECRET_KEY_PREFIX = "pepper-"


def pepper_secret_key(pepper_id: int) -> str:
    """Return the Juju secret content key for a pepper ID.

    Args:
        pepper_id: Positive integer pepper ID.

    Returns:
        A Juju-compliant secret content key.
    """
    return f"{PEPPER_SECRET_KEY_PREFIX}{pepper_id}"


def generate_pepper() -> str:
    """Generate a random NetBox API token pepper.

    Returns:
        A URL-safe random pepper long enough for NetBox's minimum length.
    """
    return secrets.token_urlsafe(64)


def parse_peppers(content: Mapping[str, str]) -> dict[int, str]:
    """Parse and validate pepper secret content.

    Args:
        content: Secret content mapping keys like ``pepper-1`` to pepper values.

    Returns:
        Pepper IDs mapped to their pepper values.

    Raises:
        ValueError: If the content is empty, malformed, or has an invalid pepper.
    """
    if not content:
        raise ValueError("API token pepper secret is empty")

    peppers: dict[int, str] = {}
    for key, pepper in content.items():
        if not isinstance(key, str) or not key.startswith(PEPPER_SECRET_KEY_PREFIX):
            raise ValueError(f"API token pepper secret key {key!r} is not valid")
        try:
            pepper_id = int(key.removeprefix(PEPPER_SECRET_KEY_PREFIX))
        except ValueError as exc:
            raise ValueError(f"API token pepper ID {key!r} is not an integer") from exc
        if pepper_id < 1:
            raise ValueError(f"API token pepper ID {pepper_id} must be positive")
        if not isinstance(pepper, str) or len(pepper) < MIN_PEPPER_LENGTH:
            raise ValueError(
                f"API token pepper {pepper_id} must be at least {MIN_PEPPER_LENGTH} characters"
            )
        peppers[pepper_id] = pepper
    return peppers


class TokenPeppers(ops.Object):
    """Manage NetBox API token peppers as an application-owned Juju secret.

    The secret is owned by the application and located by a stable label, so all units
    can read the same peppers without storing a secret identifier in a relation databag.
    """

    def __init__(self, charm: ops.CharmBase, label: str = TOKEN_PEPPERS_SECRET_LABEL):
        """Initialize the TokenPeppers storage.

        Args:
            charm: The charm that owns the secret.
            label: The Juju secret label used to store and locate the peppers.
        """
        super().__init__(parent=charm, key=label)
        self._charm = charm
        self._label = label

    def _get_secret(self) -> ops.Secret | None:
        """Return the application pepper secret if it exists, otherwise None.

        Returns:
            The application secret, or None if it has not been created yet.
        """
        try:
            return self._charm.model.get_secret(label=self._label)
        except ops.SecretNotFoundError:
            return None

    def initialize(self) -> None:
        """Create the pepper secret with pepper ID 1 if it does not exist.

        Only the leader unit creates the secret. The operation is idempotent.
        """
        if not self._charm.unit.is_leader():
            return
        if self._get_secret() is not None:
            return
        self._charm.app.add_secret({pepper_secret_key(1): generate_pepper()}, label=self._label)

    @property
    def is_ready(self) -> bool:
        """Return whether the pepper secret is available.

        Returns:
            True if the pepper secret exists and can be read, False otherwise.
        """
        return self._get_secret() is not None

    def get_peppers(self) -> dict[int, str]:
        """Return the configured pepper IDs and values.

        Returns:
            Pepper IDs mapped to their pepper values.

        Raises:
            RuntimeError: If the pepper secret has not been created yet.
        """
        secret = self._get_secret()
        if secret is None:
            raise RuntimeError("API token pepper secret is not initialized")
        return parse_peppers(secret.get_content(refresh=True))

    def get_environment(self) -> dict[str, str]:
        """Return the workload environment containing the configured peppers.

        Returns:
            Environment variable mapping for the workload.

        Raises:
            RuntimeError: If the pepper secret has not been created yet.
        """
        peppers = self.get_peppers()
        return {
            API_TOKEN_PEPPERS_ENV: json.dumps(
                {str(pepper_id): pepper for pepper_id, pepper in sorted(peppers.items())}
            )
        }

    def rotate(self) -> int:
        """Add a new pepper with the next highest ID while keeping existing peppers.

        Existing tokens remain valid because NetBox keeps their pepper ID. New tokens
        use the highest pepper ID.

        Returns:
            The ID of the newly added pepper.

        Raises:
            RuntimeError: If the pepper secret has not been created yet.
        """
        secret = self._get_secret()
        if secret is None:
            raise RuntimeError("API token pepper secret is not initialized")
        peppers = parse_peppers(secret.get_content(refresh=True))
        new_id = max(peppers) + 1
        updated = {
            pepper_secret_key(pepper_id): pepper for pepper_id, pepper in sorted(peppers.items())
        }
        updated[pepper_secret_key(new_id)] = generate_pepper()
        secret.set_content(updated)
        return new_id
