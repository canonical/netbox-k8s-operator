# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Tests for the charm-managed NetBox API token peppers."""

import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from ops import testing

from charm import NetboxCharm
from token_peppers import (
    API_TOKEN_PEPPERS_ENV,
    TOKEN_PEPPERS_SECRET_LABEL,
    generate_pepper,
    parse_peppers,
    pepper_secret_key,
)


@pytest.fixture
def context(tmp_path: Path) -> Iterator[testing.Context[NetboxCharm]]:
    """Run the actual root charm with its extension-provided metadata."""
    manifest = yaml.safe_load(Path("charmcraft.yaml").read_text())
    manifest.update(
        containers={"app": {"resource": "app-image"}},
        resources={"app-image": {"type": "oci-image"}},
        peers={"peers": {"interface": "peers"}},
        provides={
            "metrics-endpoint": {"interface": "prometheus_scrape"},
            "grafana-dashboard": {"interface": "grafana_dashboard"},
        },
    )
    manifest["requires"].update(
        ingress={"interface": "ingress", "limit": 1},
        logging={"interface": "loki_push_api"},
    )
    manifest["actions"] = {
        **manifest.get("actions", {}),
        "rotate-secret-key": {},
        "create-superuser": {
            "params": {"username": {"type": "string"}, "email": {"type": "string"}}
        },
    }
    with patch.object(NetboxCharm, "build_cos_dir", return_value=tmp_path):
        yield testing.Context(NetboxCharm, meta=manifest)


def make_state(
    *, leader: bool = True, secrets: list[testing.Secret] | None = None
) -> testing.State:
    return testing.State(
        leader=leader,
        relations=[testing.PeerRelation("peers")],
        containers=[testing.Container("app", can_connect=False)],
        secrets=secrets or [],
    )


def stored_secret(pepper: str) -> testing.Secret:
    return testing.Secret(
        label=TOKEN_PEPPERS_SECRET_LABEL,
        owner="app",
        tracked_content={pepper_secret_key(1): pepper},
    )


def test_leader_initializes_pepper_secret(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: Deploy the charm without a pepper secret.
    act: Reconcile the charm as leader.
    assert: An application-owned secret containing pepper ID 1 is created.
    """
    new_state = context.run(context.on.config_changed(), make_state())

    secret = new_state.get_secret(label=TOKEN_PEPPERS_SECRET_LABEL)
    peppers = parse_peppers(secret.tracked_content)
    assert secret.owner == "app"
    assert list(peppers) == [1]
    assert len(peppers[1]) >= 50


def test_non_leader_waits_for_pepper_secret(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: Deploy a non-leader unit before the leader creates the pepper secret.
    act: Reconcile the charm.
    assert: The unit waits without creating its own pepper.
    """
    new_state = context.run(context.on.config_changed(), make_state(leader=False))

    with pytest.raises(KeyError):
        new_state.get_secret(label=TOKEN_PEPPERS_SECRET_LABEL)
    assert new_state.unit_status == testing.WaitingStatus("Waiting for API token pepper creation")


def test_workload_environment_contains_peppers(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: A pepper secret with two peppers exists.
    act: Read the peppers and generate the workload environment.
    assert: The peppers are parsed into an integer-keyed mapping and exposed as JSON.
    """
    first_pepper = "a" * 60
    second_pepper = "b" * 60
    secret = testing.Secret(
        label=TOKEN_PEPPERS_SECRET_LABEL,
        owner="app",
        tracked_content={
            pepper_secret_key(1): first_pepper,
            pepper_secret_key(2): second_pepper,
        },
    )

    app_secret = testing.Secret(
        label="app-secret-key",
        owner="app",
        tracked_content={"value": "s" * 60},
    )
    with context(context.on.update_status(), make_state(secrets=[secret, app_secret])) as manager:
        environment = manager.charm._token_peppers.get_environment()
        app_environment = manager.charm._create_app().gen_environment()

    assert json.loads(environment[API_TOKEN_PEPPERS_ENV]) == {
        "1": first_pepper,
        "2": second_pepper,
    }
    assert app_environment[API_TOKEN_PEPPERS_ENV] == environment[API_TOKEN_PEPPERS_ENV]


def test_rotate_action_adds_new_pepper(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: A pepper secret with pepper ID 1 exists.
    act: Run the rotate-api-token-pepper action as leader.
    assert: Pepper ID 2 is added and pepper ID 1 is preserved.
    """
    old_pepper = "a" * 60
    state = make_state(secrets=[stored_secret(old_pepper)])

    new_state = context.run(context.on.action("rotate-api-token-pepper"), state)

    assert context.action_results == {"status": "success", "pepper-id": "2"}
    secret = new_state.get_secret(label=TOKEN_PEPPERS_SECRET_LABEL)
    peppers = parse_peppers(secret.latest_content)
    assert list(peppers) == [1, 2]
    assert peppers[1] == old_pepper
    assert peppers[2] != old_pepper
    assert len(peppers[2]) >= 50


def test_rotate_action_requires_leader(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: A pepper secret exists on a non-leader unit.
    act: Run the rotate-api-token-pepper action.
    assert: The action fails without changing the secret.
    """
    state = make_state(leader=False, secrets=[stored_secret("a" * 60)])

    with pytest.raises(testing.ActionFailed, match="only leader unit"):
        context.run(context.on.action("rotate-api-token-pepper"), state)


def test_rotate_action_requires_initialized_secret(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: The pepper secret has not been created yet.
    act: Run the rotate-api-token-pepper action.
    assert: The action fails because the charm is still initializing.
    """
    with pytest.raises(testing.ActionFailed, match="still initializing"):
        context.run(context.on.action("rotate-api-token-pepper"), make_state())


@pytest.mark.parametrize(
    "content, message",
    [
        ({}, "empty"),
        ({"one": "a" * 60}, "not valid"),
        ({"pepper-one": "a" * 60}, "not an integer"),
        ({"pepper-0": "a" * 60}, "positive"),
        ({"pepper-1": "short"}, "at least 50"),
    ],
)
def test_parse_peppers_rejects_invalid_secret(content: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_peppers(content)


def test_generate_pepper_has_minimum_length() -> None:
    pepper = generate_pepper()
    assert len(pepper) >= 50
    assert generate_pepper() != pepper
