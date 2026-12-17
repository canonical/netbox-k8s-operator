# Actions

See the [actions reference](https://charmhub.io/netbox-k8s/actions) for the generated
action reference.

## `rotate-api-token-pepper`

Replaces the charm-generated NetBox API token pepper. All existing v2 API tokens become
invalid immediately and must be recreated. The pepper ID stays `1`, so the new pepper
replaces the old one rather than adding to a growing pepper list.

The action requires confirmation and must be run when NetBox has a single unit. For a
high-availability deployment, scale down to one unit, rotate, issue replacement tokens,
and scale back up:

```shell
juju scale-application netbox-k8s 1
juju run netbox-k8s/leader rotate-api-token-pepper confirm=true
juju scale-application netbox-k8s 3
```

The action cannot rotate a pepper supplied through the `api-token-pepper` configuration
option. To rotate a user-owned pepper, update that Juju secret instead.
