# Actions

See the [actions reference](https://charmhub.io/netbox-k8s/actions) for the generated
action reference.

## `rotate-api-token-pepper`

Replaces the charm-generated NetBox API token pepper. All existing v2 API tokens become
invalid and must be recreated. The pepper ID stays `1`, so the new pepper replaces the
old one rather than adding to a growing pepper list.

The action requires confirmation:

```shell
juju run netbox-k8s/leader rotate-api-token-pepper confirm=true
```

In a multi-unit deployment, units adopt the new pepper as each unit is reconciled and
restarted. Wait until all NetBox units are `active` before issuing replacement v2 API
tokens; tokens issued while the roll-out is in progress may fail on units that have not
restarted yet.

The action cannot modify a pepper supplied through the `api-token-pepper` configuration
option. To rotate a user-owned pepper, update that Juju secret instead. Units adopt the
updated user secret independently during reconciliation, so wait until all units are
`active` before issuing replacement tokens.

```{warning}
Unsetting `api-token-pepper` after it was configured has the same effect as this
action: the charm generates a brand new pepper and every existing v2 API token
becomes invalid, with no confirmation step. Before unsetting the option, make sure
that is what you want.
```
