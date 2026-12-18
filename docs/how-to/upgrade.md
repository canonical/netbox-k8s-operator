# How to upgrade

```{important}
Before upgrading, make sure to back up your PostgreSQL database. You can check how to backup in
[the PostgreSQL charm documentation](https://canonical.com/data/postgresql/docs/16/how-to/back-up-and-restore/).
```

```{important}
NetBox 4.7 requires PostgreSQL 15 or later. If you run PostgreSQL 14, migrate to a newer
PostgreSQL before refreshing the charm. See
[Upgrade to NetBox 4.7](upgrade-to-netbox-4.7.md). The charm doesn't check the PostgreSQL
version, so check it yourself before upgrading.
```

```{warning}
Like the application secret key, the NetBox API token pepper is stored in an
application-owned Juju secret. That secret is discarded if you remove and redeploy
the application. Before removing NetBox, either configure the `api-token-pepper`
option with a user-owned Juju secret, or reveal the generated `api-token-pepper`
secret and securely save its `value` field. After redeploying, grant that secret to
the new application or create and configure a user-owned secret with the saved
value before integrating the existing database. Without the same pepper, existing
v2 API tokens stop working.
```

NetBox supports direct upgrades to any newer release with one exception: major version upgrades. You must be on the latest minor release of your current version before upgrading to the next major version.

## Upgrading to NetBox 4.7

NetBox 4.7 requires PostgreSQL 15 or later and Redis or Valkey 6.0 or later. See
[Upgrade to NetBox 4.7](upgrade-to-netbox-4.7.md) for the procedure.

## Upgrading to the Ubuntu 26.04 LTS charm

This release moves the charm and rock to Ubuntu 26.04 LTS. Refresh in place with
`juju refresh netbox-k8s --base ubuntu@26.04`. See
[Migrate to the Ubuntu 26.04 LTS charm and Valkey](migrate-to-26.04-and-valkey.md)
for the full procedure, including Terraform. Also note:

* The OCI resource is renamed from `django-app-image` to `app-image`.
* The `redis` integration is still supported. The new `valkey` integration
  can be used instead, but exactly one of the two must be integrated.
* The 26.04 charm changes the container name and Juju 3.x and 4.0 have a bug that is related to not deleting old containers (See
[LP#1991955](https://bugs.launchpad.net/juju/+bug/1991955).). For these Juju versions, remove the `netbox-k8s` application and redeploy it; with Terraform, run `terraform plan` to review the changes and then `terraform apply` to perform them.

## Minor version upgrade

To refresh the charm within the current channel (e.g., getting the latest patch or minor version):

```
juju refresh netbox-k8s
```

## Major version upgrade

To upgrade to a new major version, switch the charm channel:

```
juju refresh netbox-k8s --channel=5/stable
```

**Note:** The charm handles the migration logic automatically by renaming the upstream `upgrade.sh` file to `migrate.sh`. This allows the 12-factor framework to execute the script during the charm refresh, ensuring the database is migrated before the service restarts.
