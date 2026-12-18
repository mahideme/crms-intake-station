# CRMS intake station

FastAPI service (`main.py`) with a PostgreSQL database, and a PySide6 desktop
client (`crms_desktop_app.py`) that talks only to the API.

## Set up the database

Run these as the database owner (usually `postgres`):

```
createdb -U postgres crms_db
psql -U postgres -d crms_db -v ON_ERROR_STOP=1 -f migrate_crms.sql
psql -U postgres -d crms_db -v ON_ERROR_STOP=1 -f create_app_role.sql
psql -U postgres -d crms_db -c "\password crms_app"
```

- `migrate_crms.sql` creates or updates the tables. It is safe to re-run.
- `create_app_role.sql` creates `crms_app`, the role the API uses. It can read
  and write rows but can't change the schema, TRUNCATE anything, or edit or
  delete audit records. Re-run it after `migrate_crms.sql` adds a table.

Copy `.env.example` to `.env` and put the `crms_app` password in `DATABASE_URL`.
Never commit `.env`.

## Run the API

```
pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8000
```

## Run the tests

The tests need an empty, throwaway database. They drop and rebuild it on every
test, so never point them at `crms_db`.

```
createdb -U postgres crms_test
set CRMS_TEST_DATABASE_URL=postgresql+psycopg://postgres:PASSWORD@127.0.0.1:5432/crms_test
pytest -q
```

(`export` instead of `set` on Linux or macOS.) Install the test tools first
with `pip install -r requirements-dev.txt`, and run `ruff check .` before you
push. GitHub Actions runs the lint, a dependency vulnerability check and the
tests on every pull request.

## Backups

`scripts/crms_backup.py` backs up the database and the photo store
(`originals/` and `organized/` under `C:\CRMS_Data`), checks the backup, and
runs a restore drill. Back up to a drive that isn't the host PC's own disk,
such as an external drive, and copy it to a second PC regularly.

```
set CRMS_BACKUP_DATABASE_URL=postgresql://postgres:PASSWORD@127.0.0.1:5432/crms_db
python scripts\crms_backup.py backup --dest E:\CRMS_Backups
python scripts\crms_backup.py verify --dest E:\CRMS_Backups
python scripts\crms_backup.py restore-drill --dest E:\CRMS_Backups --scratch-url postgresql://postgres:PASSWORD@127.0.0.1:5432/postgres
```

- `backup` keeps 30 days of database dumps (never fewer than 7) and copies
  only new or changed photos. Each dump has a `.json` file next to it with the
  row counts and a SHA-256 for every photo.
- `verify` checks that the newest dump is readable and that every photo copy
  still matches its hash.
- `restore-drill` restores the newest dump into a temporary database, compares
  the row counts, checks the photos, and then drops the temporary database. It
  doesn't touch `crms_db`. Run it once a month and keep the output as the
  drill record.

- If `--storage` points at a missing folder, or at a folder without
  `originals/` or `organized/`, `backup` fails instead of reporting 0 photos.
- Photos in the store shouldn't change once saved. If an original no longer
  matches the copy from the last backup, `backup` moves the old copy to
  `photos_previous/<date>/` instead of overwriting it, prints a NOTE, and exits
  with code 1 so someone looks at it. Check which version is right before
  deleting either one.

`pg_dump` must be the same major version as the database server or newer, and
`pg_restore` must not be newer than the server it restores into; the script
checks both and says which `--pg-bin` to use. The live server is PostgreSQL 18,
so use the version 18 tools: if they aren't on PATH, add
`--pg-bin "C:\Program Files\PostgreSQL\18\bin"` before the command. To run the backup every night, create a Windows Task
Scheduler task that runs the `backup` line, then `verify`, at 23:00. Both
commands exit with code 1 on failure, so the task shows as failed.
