# PostgreSQL on a dedicated three-host Relay installation

`cluster.py` provisions one PostgreSQL 18 member, a voting etcd peer, Patroni and a local HAProxy router per host. Each database has its own disk. Three etcd voters keep a majority after a single host fails. Patroni requires a synchronous standby for acknowledged application writes and elects a new primary when the old leader lease expires. The observer never promotes a node.

This launcher is for a fresh Ubuntu 26.04 lab with three trusted machines. Use static private addresses and restrict all inter-host traffic to the three peers. Allow PostgreSQL TCP 5432, etcd peer TCP 12380 and Patroni health TCP 18008 between them. Expose none to the internet. The etcd client endpoint and the local writer proxy listen on loopback only. PostgreSQL uses SCRAM and TLS, and etcd peers use automatic TLS certificates. The lab depends on peer isolation for server identity and trusts local users. These self-signed credentials do not establish a production PKI.

## Start a fresh deployment

1. On each host enable the Ubuntu main and universe archives, run `sudo apt-get update` and stage `cluster.py`. Run as the Ubuntu operator on temporary machines with an independent teardown deadline. Use a fresh environment without an existing PostgreSQL database, HAProxy, Patroni or etcd. Setup installs distribution packages and disables their default service units. Relay uses independent, boot-enabled units `relay-etcd`, `relay-patroni` and `relay-pg-router`.
2. Generate one random 32-byte value for the deployment, encoded as 64 lower-case hex characters. Supply the same value on standard input through a protected pipe to all three setup calls. Keep it out of shell history, arguments, reports and logs. Run the following in parallel on each host with the same ordered list of addresses and its own zero-based index.

```sh
sudo -n python3 scripts/ha/pg/cluster.py setup "$index" "$ip0" "$ip1" "$ip2"
```

3. On the desired first database primary, run `sudo -n python3 scripts/ha/pg/cluster.py start --primary` once. This waits for Patroni's leader lock and initializes an empty database and application role before replicas join. Only bootstrap DDL uses local commit. Start the other two hosts with `sudo -n python3 scripts/ha/pg/cluster.py start`. Each replica requests a fast initial base backup checkpoint on the empty deployment.
4. Retry `sudo -n python3 scripts/ha/pg/cluster.py check --members 3` until every host reports the same leader, system identifier and timeline, all three nodes streaming or primary, and one synchronous replica. The probe waits for the same synchronous standby to appear in both PostgreSQL and Patroni’s quorum record. The database can report synchronous replication before the standby is eligible for promotion. Only then admit workflow traffic. Never use `start --primary` again to recover a failed node.

Workers running as `ubuntu` read `/home/ubuntu/.relay-ha/dsn` from their own host. This references a mode-0600 passfile and uses the local router on port 5433. Load the DSN into a service environment or pass it to `Engine`. Keep the passfile local. The router checks Patroni's [primary endpoint](https://patroni.readthedocs.io/en/latest/rest_api.html#health-check-endpoints) and closes stale connections when the primary changes. Applications must reconnect and verify receipts for uncertain commits.

## Check a forced stop

With the original host powered off, poll `check --members 2` on both surviving machines. Confirm the same system identifier, a higher timeline, a different leader, one synchronous replica and an unchanged workflow receipt. The probe checks the elected DCS leader against the database selected by HAProxy, the writer's actual streaming and sync state, and the application role's database and schema access. It emits no private addresses or passwords. After the old host returns, wait for `check --members 3`. Patroni can rewind the old primary when the necessary WAL remains available. If rejoin fails, keep the node out of service and investigate. No automatic destructive reinitialization is enabled.

The leader TTL is 20 seconds. Client-visible interruption also includes election, promotion, replication and reconnection. With no eligible synchronous standby, application writes may block by design. [Patroni's strict synchronous mode](https://patroni.readthedocs.io/en/latest/replication_modes.html#synchronous-mode) protects acknowledged transactions within the stated failure model. The lab assumes a powered-off host, reachable quorum and trusted networking. It does not exercise arbitrary network isolation, dual host loss, backups or disaster recovery. Use independent host fencing, authenticated peer certificates, credential rotation and tested backups before deploying beyond this lab.
