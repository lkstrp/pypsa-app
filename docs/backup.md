# Backup and restore

A server is restored from a backup of its database, its configuration and the bucket, which keeps
what a recent backup names. This page has the commands for the compose stack. They use the default
`POSTGRES_USER` and `POSTGRES_DB`, both `pypsa_app`. Add the overlays you start the stack with, such
as `-f compose/compose.microvm.yaml`, to every command.

## What lies where

| Place | Holds | Back it up |
|-------|-------|------------|
| Database | Accounts, projects, chats, reports, runs, versions and the names of all files | Yes |
| Configuration | `compose/.env`, the backends file, your compose overrides, the SSH key and known hosts of a cluster | Yes, apart from the dump, since it holds secrets |
| Bucket | The files themselves | Keep deleted files for some days, if the provider can. With versioning, add a lifecycle rule that expires noncurrent versions after some days, otherwise deleted files stay forever |
| Disk (the volumes `projects`, `store`, `data` and `runner`) | Copies the app builds again | No |

## How long a backup is good

At the defaults a backup can be restored for at least 14 days: the bucket still has every file of
each project as it was at the time of the backup. A version stays for 30 days after a newer one
replaced it, and a file no version names stays for 7 more days. Lowering
`PYPSA_APP_STORE_RETENTION_DAYS` or `PYPSA_APP_STORE_GC_GRACE_SECONDS` shortens that.

If the database is lost or empty, stop the worker within 7 days. It is the part that deletes files,
and with an empty database no file has a name:

```bash
docker compose -f compose/compose.yaml stop worker
```

## Back up

```bash
(umask 077; docker compose -f compose/compose.yaml exec -T postgres \
  pg_dump -U pypsa_app -Fc pypsa_app > pypsa-app.dump.part \
  && mv pypsa-app.dump.part "pypsa-app-$(date +%F).dump")
```

Run it every night from a script, since a crontab line treats `%` as a line break. Keep the dumps of
at least the last 14 days: if the database is lost, the newest ones can be empty. A failed dump
leaves only a `.part` file.

Pin `PYPSA_APP_TAG` to a release before the first dump and note it with each one. The default
`latest` can be another release by the time of the restore. A dump is as sensitive as the database,
so store it accordingly, outside the checkout.

## Restore

Use the release the dump was made with, by setting `PYPSA_APP_TAG`. Another release can refuse the
database. Keep `PYPSA_APP_INFRA_DB_RESET_ON_DRIFT` off, it would drop the restored data.

1. Stop the app. Never add `-v`, it deletes the volumes. This also empties the Redis cache.

   ```bash
   docker compose -f compose/compose.yaml down
   ```

2. Start the database alone.

   ```bash
   docker compose -f compose/compose.yaml up -d --wait postgres
   ```

3. Restore the dump into an empty database. **This deletes the present database.** If it can still be
   read, dump it first under another file name.

   ```bash
   docker compose -f compose/compose.yaml exec postgres dropdb -U pypsa_app --force pypsa_app
   docker compose -f compose/compose.yaml exec postgres createdb -U pypsa_app pypsa_app
   docker compose -f compose/compose.yaml exec -T postgres \
     pg_restore -U pypsa_app -d pypsa_app --no-owner --exit-on-error < pypsa-app-YYYY-MM-DD.dump
   ```

4. Move the project folders aside. They can be newer than the restored database, and the app would
   then leave them as they are. The `store` volume stays, its files are named by their content.

   ```bash
   docker compose -f compose/compose.yaml run --rm --no-deps --entrypoint sh api -c \
     'mkdir /data/projects/.before-restore && find /data/projects -mindepth 1 -maxdepth 1 -type d ! -name ".*" -exec mv -t /data/projects/.before-restore {} +'
   ```

5. Start the app. The worker builds the project folders again from their versions, on start and
   before a run or an answer of the assistant. A project lists no files until its folder is
   built, which can take a few minutes after the start.

   ```bash
   docker compose -f compose/compose.yaml up -d
   ```

6. Look at some projects and their files. Once everything looks right, delete the old folders.

   ```bash
   docker compose -f compose/compose.yaml run --rm --no-deps --entrypoint sh api -c \
     'rm -rf /data/projects/.before-restore'
   ```

## What is lost

- Everything since the backup.
- Access that was taken away after the backup comes back: old passwords, ended sign-ins, disabled
  or deleted accounts, removed admin rights, removed project roles and the visibility of projects to
  everyone. Take it away again. To end all sign-ins, run this after step 3, before you start the app:

  ```bash
  docker compose -f compose/compose.yaml exec postgres \
    psql -U pypsa_app pypsa_app -c 'DELETE FROM sign_ins'
  ```

- A project that was deleted after the backup comes back, without its files if the delete is more
  than a week old. Delete it again.
- Console logs of runs that were deleted after the backup, or still open at the time of it, can be
  missing or cut short if the backup is more than a week old.
- Runs, answers and emails that were open at the time of the backup are picked up again. Check the
  run list after the start.
