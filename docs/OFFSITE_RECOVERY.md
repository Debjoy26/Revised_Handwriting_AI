# Off-VPS recovery and synchronous PostgreSQL standby

The recovery host runs a PostgreSQL 16 physical standby and Barman with separate data directories. The standby protects acknowledged database commits against loss of the primary. Barman retains base backups and WAL for point-in-time recovery. A private, versioned S3 bucket holds uploaded files independently of both servers. Until the restore and failover drills pass, use the recovery procedures in the [production runbook](OPERATIONS.md).

## Set up PostgreSQL connections

1. Take an immediate production backup using `/opt/nbai/infra/backup.sh`. Confirm the standby and Barman storage are on the recovery host, with enough free space for two database copies plus the retained backup and WAL history. Install Docker, Compose, Barman, and the PostgreSQL 16 client tools there.
2. Create a dedicated SSH account on the primary and a `nbai-tunnel` service account on the recovery host. Restrict the primary account to public-key authentication and local forwarding to `127.0.0.1:5433` using SSH `AllowTcpForwarding local` and `PermitOpen 127.0.0.1:5433`. Deny shell commands, PTY, agent and X11 forwarding. On the recovery host configure the service account's `nbai-primary` SSH alias and pin the verified host key in its known hosts. Install and start `infra/offsite/nbai-pg-tunnel.service`. The primary database continues to publish on loopback only. Standby and Barman connect solely through `127.0.0.1:55432` on the recovery host.
3. On the primary, open an administrative `psql` session into the `postgres` database in the `db` container. Confirm `wal_level` is `replica` or higher, `fsync` and `full_page_writes` are on, and there are enough free WAL senders for the standby, Barman and a base backup. Allow one physical slot each for the standby and the Barman receiver. Set `max_slot_wal_keep_size` according to the primary's disk and measured WAL growth, with alerts well before a slot reaches that cap. Configure these values on the primary before creating slots.

```sql
CREATE ROLE nbai_standby LOGIN REPLICATION;
CREATE ROLE nbai_backup_stream LOGIN REPLICATION;
CREATE ROLE nbai_backup_monitor LOGIN;
GRANT pg_read_all_settings, pg_read_all_stats, pg_checkpoint TO nbai_backup_monitor;
GRANT EXECUTE ON FUNCTION pg_backup_start(text, boolean), pg_backup_stop(boolean),
  pg_switch_wal(), pg_create_restore_point(text) TO nbai_backup_monitor;
```

Set each password through `psql`'s `\password` prompt. In the primary's active `pg_hba.conf`, insert the following rules **before** broad matching entries. Replace `TUNNEL_SOURCE/32` with the address PostgreSQL sees for the Docker-published loopback connection, usually the `infra_default` gateway. Inspect the server log to confirm that address if authentication fails. Check `pg_hba_file_rules` for errors and reload the configuration.

```text
host replication nbai_standby,nbai_backup_stream TUNNEL_SOURCE/32 scram-sha-256
host replication nbai_standby,nbai_backup_stream all reject
host postgres nbai_backup_monitor TUNNEL_SOURCE/32 scram-sha-256
host all nbai_standby,nbai_backup_stream,nbai_backup_monitor all reject
```

Store the replication credential in a standby passfile and the two Barman credentials in `~barman/.pgpass`, readable only by the corresponding service account. Each passfile line follows `127.0.0.1:55432:DATABASE:USER:PASSWORD`. Use `replication` as the database for the streaming roles and `postgres` for `nbai_backup_monitor`.

## Seed the standby and start PITR

Create the standby slot on the primary with `SELECT pg_create_physical_replication_slot('nbai_offsite');`. A slot can retain WAL while its consumer is unavailable. Monitor slot status, retained bytes and free space from this point.

On the recovery host, set and export `NBAI_STANDBY_DATA_DIR` to a **new, empty** absolute directory and `NBAI_STANDBY_PASSFILE` to the absolute standby passfile path. Set ownership of both to the image's `postgres` UID and give the passfile mode `0600`. Use the same PostgreSQL 16 Alpine image as production.

```bash
docker run --rm --network host --user postgres \
  --mount "type=bind,src=$NBAI_STANDBY_DATA_DIR,dst=/seed" \
  --mount "type=bind,src=$NBAI_STANDBY_PASSFILE,dst=/run/nbai-replication.pgpass,readonly" \
  -e PGPASSFILE=/run/nbai-replication.pgpass postgres:16-alpine \
  pg_basebackup -w -d 'host=127.0.0.1 port=55432 user=nbai_standby application_name=nbai_offsite passfile=/run/nbai-replication.pgpass connect_timeout=5' \
  -D /seed -R -X stream -S nbai_offsite -P
docker compose -f infra/offsite/compose.yaml up -d standby
```

Install `infra/offsite/nbai-barman.conf` in `/etc/barman.d/`. Run these on the recovery host. Keep the Barman catalog and backup files on storage independent of the primary. Protect that storage and take separately retained copies if you also need to survive loss of the recovery host.

```bash
sudo -u barman barman receive-wal --create-slot nbai
sudo -u barman barman cron
sudo -u barman barman switch-wal --force --archive nbai
sudo -u barman barman check nbai
sudo -u barman barman backup --wait nbai
sudo -u barman barman verify-backup nbai latest
```

Before the first base backup, `barman check` can report missing backup history. Resolve all failed checks after the initial verified backup. Install the following entries in the recovery host's `/etc/cron.d/nbai-barman`, reusing packaged `barman cron` scheduling if it already runs every minute. Send cron failures to monitoring.

```cron
* * * * * barman /usr/bin/barman cron
15 2 * * * barman /usr/bin/barman backup --wait nbai
```

Alert on Barman check failures, backup age, WAL receive/flush lag, slot invalidation and disk space. Measure the recovery-point lag in a restore drill using a known write after the base backup. Use partial WAL in the drill to check the latest recoverable point. Barman is an asynchronous archive and its recovery point depends on the WAL available on the recovery host. Keep the primary's normal five-minute and pre-deploy backups.

## Copy and enable off-VPS media

Create a dedicated S3 bucket with versioning enabled, public access blocked and an agreed retention period for older versions. Give the application credentials access to list the bucket and read and write its objects. Keep the ability to change versioning, bucket policy, and delete versions with a separate recovery administrator. Set `NBAI_MEDIA_S3_BUCKET`, `AWS_DEFAULT_REGION` and the AWS credentials through the VPS `.env` or its production secret store. The application stores each new object in S3 and on the original media path before committing its database reference. Workers use the same backend. The existing local media paths and database file names are valid for older builds during rollback.

Copy the existing media tree to the **root of the dedicated bucket**, preserving relative paths and keeping all existing versions. First run while the app is online. Then pause media writers, run it again and compare source and bucket inventories. Check existing images and PDFs under their original database keys. Enable S3 on web and worker containers together after the second pass succeeds. During rollback to a filesystem-only build, keep local copies and seed any replacement host's media directory from the bucket before starting that build.

```bash
aws s3api get-bucket-versioning --bucket "$NBAI_MEDIA_S3_BUCKET"
aws s3 sync /var/www/handwriting/data/media/ "s3://$NBAI_MEDIA_S3_BUCKET/" --only-show-errors
```

On an isolated stack with the same configuration, test an image upload and a PDF upload through the worker, including current signed URLs or the authenticated working-image endpoint. Verify the copies in S3 and on disk. Simulate failed S3 writes and verify the upload returns an error and leaves no new document or page rows. An interrupted upload may leave an unreferenced file in storage.

## Enable synchronous commits last

From the primary, verify that exactly one WAL sender has standby application name `nbai_offsite`, uses role `nbai_standby`, is `streaming`, and its `flush_lsn` is caught up or within the expected network lag. Verify Barman uses its own application name and that an isolated PITR restore and the media checks have passed.

```sql
SELECT application_name, usename, state, sync_state, flush_lsn, replay_lsn,
       pg_wal_lsn_diff(pg_current_wal_flush_lsn(), flush_lsn) AS flush_lag_bytes
FROM pg_stat_replication;

-- Run outside a transaction, once the intended standby is healthy.
ALTER SYSTEM SET synchronous_commit = 'on';
ALTER SYSTEM SET synchronous_standby_names = 'FIRST 1 (nbai_offsite)';
SELECT pg_reload_conf();
```

Confirm `SHOW synchronous_commit` returns `on` on a fresh application connection and the designated replica reports `sync`. Check for database or role overrides. The primary now waits for the standby to flush committed WAL to disk. A missing standby blocks write acknowledgments. Alert immediately on loss of `sync` state and monitor write latency and sessions waiting on `SyncRep`. Keep application database statement timeouts disabled for these commits and avoid canceling `SyncRep` waits, since PostgreSQL can finish a canceled wait with a local commit and a warning. Run the disconnect and reconnect drill in isolation before the production switch.

## Restore and fail over

For a bad edit or deletion, restore the base backup plus archived WAL to a **new directory** with Barman. For example, on the recovery host with Barman 3.21, use `barman restore nbai BACKUP_ID /path/to/new/restore --target-time 'YYYY-MM-DD HH:MM:SS+00' --target-action pause --no-get-wal --partial-wal`. Choose a completed backup before the target. Start the restored cluster with PostgreSQL 16 on an isolated socket and port and verify the expected transaction boundaries, RLS roles and referenced media. Restore an older S3 object version when the database state references a previous file. Verify the saved recovery timestamp and required files before redirecting app traffic.

For primary loss, fence the original host before promoting a standby so there can only be one writable primary. While the recovery host is isolated, confirm the surviving standby has replayed its received WAL and verify a previously confirmed document and its remote media. Provision a new synchronous follower, repoint WAL archiving and take a new base backup after promotion. To preserve the original durability requirement after failover, resume confirmed writes only once the new primary has a healthy synchronous follower. The standby Compose service guards against restarting a promoted directory as a standby. Promotion requires deliberately placing that data directory under the new primary's service configuration.

See the PostgreSQL documentation for [synchronous replication](https://www.postgresql.org/docs/16/warm-standby.html#SYNCHRONOUS-REPLICATION) and [point-in-time recovery](https://www.postgresql.org/docs/16/continuous-archiving.html). See the Barman documentation for the [streaming architecture](https://docs.pgbarman.org/release/3.21.0/user_guide/architectures.html) and [targeted recovery](https://docs.pgbarman.org/release/3.21.0/user_guide/recovery.html).
