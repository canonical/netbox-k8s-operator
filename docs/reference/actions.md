# Actions

See the [actions reference](https://charmhub.io/netbox-k8s/actions) for the generated
action reference.

## `rotate-api-token-pepper`

Adds a new NetBox API token pepper and preserves all existing peppers. New v2 API tokens
use the highest pepper ID, while tokens created with earlier peppers remain valid. Run
this action on the leader unit:

```shell
juju run netbox-k8s/leader rotate-api-token-pepper
```

The action result includes the ID of the newly added pepper.
