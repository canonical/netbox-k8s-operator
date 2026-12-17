# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Tests for the NetBox API token pepper storage."""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from ops import pebble, testing

from charm import NetboxCharm
from token_peppers import (
    PEPPER_NOTIFICATION_PEER_KEY,
    TOKEN_PEPPER_CONFIG_OPTION,
    TOKEN_PEPPER_SECRET_KEY,
    TOKEN_PEPPER_SECRET_LABEL,
    generate_pepper,
    parse_secret_value,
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
    manifest["config"]["options"]["webserver-worker-class"] = {"type": "string"}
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
    *,
    leader: bool = True,
    config: dict[str, str] | None = None,
    secrets: list[testing.Secret] | None = None,
    can_connect: bool = False,
    container: testing.Container | None = None,
) -> testing.State:
    return testing.State(
        leader=leader,
        config=config or {},
        relations=[testing.PeerRelation("peers")],
        containers=[container or testing.Container("app", can_connect=can_connect)],
        secrets=secrets or [],
    )


def generated_secret(pepper: str) -> testing.Secret:
    return testing.Secret(
        label=TOKEN_PEPPER_SECRET_LABEL,
        owner="app",
        tracked_content={TOKEN_PEPPER_SECRET_KEY: pepper},
    )


def configured_state(
    pepper: str, *, leader: bool = True, can_connect: bool = False
) -> testing.State:
    secret_id = "secret:abcdefghijklmnopqrst"
    secret = testing.Secret(
        id=secret_id,
        tracked_content={TOKEN_PEPPER_SECRET_KEY: pepper},
    )
    return make_state(
        leader=leader,
        config={TOKEN_PEPPER_CONFIG_OPTION: secret_id},
        secrets=[secret],
        can_connect=can_connect,
    )


def test_leader_initializes_pepper_secret(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: Deploy the charm without a pepper secret.
    act: Reconcile the charm as leader.
    assert: An application-owned secret with a single value and a peer marker is created.
    """
    new_state = context.run(context.on.config_changed(), make_state())

    secret = new_state.get_secret(label=TOKEN_PEPPER_SECRET_LABEL)
    pepper = parse_secret_value(secret.tracked_content, TOKEN_PEPPER_SECRET_LABEL)
    assert secret.owner == "app"
    assert len(pepper) >= 50
    peers = next(relation for relation in new_state.relations if relation.endpoint == "peers")
    notification = peers.local_app_data[PEPPER_NOTIFICATION_PEER_KEY]
    assert notification
    assert pepper not in notification


def test_non_leader_waits_for_pepper_secret(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: Deploy a non-leader unit before the leader creates the pepper secret.
    act: Reconcile the charm.
    assert: The unit waits without creating its own pepper.
    """
    new_state = context.run(context.on.config_changed(), make_state(leader=False))

    with pytest.raises(KeyError):
        new_state.get_secret(label=TOKEN_PEPPER_SECRET_LABEL)
    assert new_state.unit_status == testing.WaitingStatus("Waiting for API token pepper creation")


def test_follower_uses_leader_created_secret(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: A leader-created pepper secret exists on a non-leader unit.
    act: Reconcile the charm.
    assert: The follower reads the shared secret and proceeds past pepper readiness.
    """
    new_state = context.run(
        context.on.config_changed(),
        make_state(leader=False, secrets=[generated_secret("a" * 60)]),
    )

    assert new_state.unit_status != testing.WaitingStatus("Waiting for API token pepper creation")


def test_workload_environment_contains_single_pepper(
    context: testing.Context[NetboxCharm],
) -> None:
    """
    arrange: A generated pepper secret and an application secret key exist.
    act: Generate the workload environment.
    assert: The pepper is exposed under fixed pepper ID 1.
    """
    pepper = "a" * 60
    app_secret = testing.Secret(
        label="app-secret-key",
        owner="app",
        tracked_content={"value": "s" * 60},
    )
    with context(
        context.on.update_status(),
        make_state(secrets=[generated_secret(pepper), app_secret]),
    ) as manager:
        framework_config = manager.charm.get_framework_config()
        environment = manager.charm._gen_environment()

    assert framework_config.api_token_pepper == pepper
    assert environment["DJANGO_API_TOKEN_PEPPER"] == pepper


def test_create_app_with_explicit_worker_class(
    context: testing.Context[NetboxCharm],
) -> None:
    """
    arrange: A generated pepper secret and an explicit webserver worker class are set.
    act: Create the WSGI application.
    assert: The application initializes and includes the API token pepper.
    """
    pepper = "a" * 60
    app_secret = testing.Secret(
        label="app-secret-key",
        owner="app",
        tracked_content={"value": "s" * 60},
    )
    container = testing.Container(
        "app",
        can_connect=True,
        layers={
            "base": pebble.Layer(
                {"services": {"django": {"override": "merge", "command": "gunicorn -k sync app"}}}
            )
        },
    )
    state = make_state(
        config={"webserver-worker-class": "sync"},
        secrets=[generated_secret(pepper), app_secret],
        container=container,
    )
    with context(context.on.update_status(), state) as manager:
        environment = manager.charm._gen_environment()

    assert environment["DJANGO_API_TOKEN_PEPPER"] == pepper


def test_configured_user_secret_takes_precedence(
    context: testing.Context[NetboxCharm],
) -> None:
    """
    arrange: Both a configured user secret and a generated secret exist.
    act: Reconcile and read the workload environment.
    assert: The configured user secret is used and no new generated secret is created.
    """
    configured_pepper = "c" * 60
    generated_pepper = "g" * 60
    state = configured_state(configured_pepper)
    state = testing.State(
        leader=True,
        config=state.config,
        relations=[testing.PeerRelation("peers")],
        containers=[testing.Container("app", can_connect=False)],
        secrets=[
            *state.secrets,
            generated_secret(generated_pepper),
        ],
    )

    state = testing.State(
        leader=True,
        config=state.config,
        relations=[testing.PeerRelation("peers")],
        containers=[testing.Container("app", can_connect=False)],
        secrets=[
            *state.secrets,
            testing.Secret(
                label="app-secret-key",
                owner="app",
                tracked_content={"value": "s" * 60},
            ),
        ],
    )
    with context(context.on.config_changed(), state) as manager:
        framework_config = manager.charm.get_framework_config()
        environment = manager.charm._gen_environment()
        manager.run()

    assert framework_config.api_token_pepper == configured_pepper
    assert environment["DJANGO_API_TOKEN_PEPPER"] == configured_pepper


def test_configured_secret_does_not_generate_app_secret(
    context: testing.Context[NetboxCharm],
) -> None:
    """
    arrange: A user-owned pepper secret is configured without a generated secret.
    act: Reconcile the charm as leader.
    assert: No generated secret or peer notification is created.
    """
    new_state = context.run(context.on.config_changed(), configured_state("c" * 60))

    with pytest.raises(KeyError):
        new_state.get_secret(label=TOKEN_PEPPER_SECRET_LABEL)
    peers = next(relation for relation in new_state.relations if relation.endpoint == "peers")
    assert PEPPER_NOTIFICATION_PEER_KEY not in peers.local_app_data


def test_configured_secret_removes_superseded_generated_secret(
    context: testing.Context[NetboxCharm],
) -> None:
    """
    arrange: A generated pepper secret and a configured user secret both exist.
    act: Reconcile the charm with the configured secret enabled.
    assert: The superseded generated secret is removed so it cannot be reused.
    """
    state = configured_state("c" * 60)
    state = testing.State(
        leader=True,
        config=state.config,
        relations=[testing.PeerRelation("peers")],
        containers=[testing.Container("app", can_connect=False)],
        secrets=[*state.secrets, generated_secret("a" * 60)],
    )

    new_state = context.run(context.on.config_changed(), state)

    with pytest.raises(KeyError):
        new_state.get_secret(label=TOKEN_PEPPER_SECRET_LABEL)


def test_configured_secret_invalid_blocks_charm(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: A configured user secret has an invalid pepper.
    act: Reconcile the charm.
    assert: The unit is blocked with a configuration error.
    """
    new_state = context.run(context.on.config_changed(), configured_state("short"))

    assert new_state.unit_status == testing.BlockedStatus(
        "Invalid API token pepper configuration: "
        f"{TOKEN_PEPPER_CONFIG_OPTION} secret value must be at least 50 characters"
    )


def test_rotate_action_replaces_pepper(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: A generated pepper secret exists and the container is ready.
    act: Run the rotate-api-token-pepper action with confirmation.
    assert: The single pepper value is replaced and the action does not expose it.
    """
    old_pepper = "a" * 60
    state = make_state(secrets=[generated_secret(old_pepper)], can_connect=True)

    new_state = context.run(
        context.on.action("rotate-api-token-pepper", params={"confirm": True}),
        state,
    )

    assert context.action_results == {
        "status": "success",
        "warning": "Existing v2 API tokens are no longer valid.",
    }
    assert context.action_results is not None
    secret = new_state.get_secret(label=TOKEN_PEPPER_SECRET_LABEL)
    assert set(secret.latest_content) == {TOKEN_PEPPER_SECRET_KEY}
    new_pepper = parse_secret_value(secret.latest_content, TOKEN_PEPPER_SECRET_LABEL)
    assert new_pepper != old_pepper
    assert len(new_pepper) >= 50
    assert all(new_pepper not in str(value) for value in context.action_results.values())
    peers = next(relation for relation in new_state.relations if relation.endpoint == "peers")
    notification = peers.local_app_data[PEPPER_NOTIFICATION_PEER_KEY]
    assert notification
    assert new_pepper not in notification


@pytest.mark.parametrize("params", [None, {"confirm": False}])
def test_rotate_action_requires_confirmation(
    context: testing.Context[NetboxCharm], params: dict | None
) -> None:
    """
    arrange: A generated pepper secret exists.
    act: Run the rotate-api-token-pepper action without confirmation.
    assert: The action fails without changing the secret.
    """
    state = make_state(secrets=[generated_secret("a" * 60)], can_connect=True)

    with pytest.raises(testing.ActionFailed, match="confirm=true"):
        context.run(context.on.action("rotate-api-token-pepper", params=params), state)


def test_rotate_action_requires_leader(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: A pepper secret exists on a non-leader unit.
    act: Run the rotate-api-token-pepper action.
    assert: The action fails without changing the secret.
    """
    state = make_state(
        leader=False,
        secrets=[generated_secret("a" * 60)],
        can_connect=True,
    )

    with pytest.raises(testing.ActionFailed, match="only leader unit"):
        context.run(
            context.on.action("rotate-api-token-pepper", params={"confirm": True}),
            state,
        )


def test_rotate_action_rejects_configured_secret(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: A user-owned pepper secret is configured.
    act: Run the rotate-api-token-pepper action.
    assert: The action fails and instructs the operator to rotate the Juju secret.
    """
    with pytest.raises(testing.ActionFailed, match="user-owned secret"):
        context.run(
            context.on.action("rotate-api-token-pepper", params={"confirm": True}),
            configured_state("c" * 60, can_connect=True),
        )


def test_rotate_action_requires_initialized_secret(context: testing.Context[NetboxCharm]) -> None:
    """
    arrange: The pepper secret has not been created yet.
    act: Run the rotate-api-token-pepper action.
    assert: The action fails because the charm is still initializing.
    """
    with pytest.raises(testing.ActionFailed, match="still initializing"):
        context.run(
            context.on.action("rotate-api-token-pepper", params={"confirm": True}),
            make_state(can_connect=True),
        )


@pytest.mark.parametrize(
    "content, message",
    [
        ({}, "missing 'value' key"),
        ({TOKEN_PEPPER_SECRET_KEY: "a" * 60, "other": "b" * 60}, "multiple values"),
        ({TOKEN_PEPPER_SECRET_KEY: "short"}, "at least 50"),
    ],
)
def test_parse_secret_value_rejects_invalid_secret(content: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_secret_value(content, TOKEN_PEPPER_CONFIG_OPTION)


def test_generate_pepper_has_minimum_length() -> None:
    pepper = generate_pepper()
    assert len(pepper) >= 50
    assert generate_pepper() != pepper
