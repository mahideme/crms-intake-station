# CRMS intake station

Office staff: see **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)** (installing, daily work, backups, updates).

FastAPI service (`main.py`) with a PostgreSQL database, and a PySide6 desktop
client (`crms_desktop_app.py`, code in `crms_desktop/`, one module per screen) that talks only to the API.

## Try it (one double-click)

On a Windows 10 or 11 PC with internet:

1. Clone this repository, or press **Code**, **Download ZIP** and unzip it.
2. Double-click **Try CRMS.cmd** (if Windows asks, choose **Run**). The first time takes a few minutes.
3. In the sign-in window press **Organizer**, **Employee** or **Admin**.

You get a working CRMS with 22 made-up children and their photos. There is nothing to install or set up first:
it gets Python if it is missing and brings its own PostgreSQL. To practise adding photos, use the `sample-photos`
folder. Close CRMS and everything stops; next time it opens with your changes still there. To start over, delete
the folder `%LOCALAPPDATA%\CRMS_try`.

The rest of this page is for a real installation and for developers.

## First-time setup (the easy way)

1. On the main PC only: install PostgreSQL (postgresql.org/download/windows) and remember the password.
2. Put the CRMS folder where it will stay (for example `C:\CRMS\app`; download the ZIP from GitHub and
   unzip it) and double-click **Install CRMS.cmd**. It asks for administrator rights, installs Python 3.12
   if missing (winget), makes `.venv`, adds a **CRMS** icon to the desktop and Start menu, and asks whether
   this is the main CRMS computer. If yes, it registers the `CRMS API` task (runs `scripts\run_api.cmd`
   as SYSTEM at every boot) and starts it. It then asks whether other office computers will use CRMS; if yes
   it makes `certs\crms.crt`/`crms.key` for this PC's name and IP addresses, serves HTTPS on the network
   (private networks only, firewall rule `CRMS API`) and shows the address and certificate to give the
   other PCs. A later run keeps that answer and keeps this PC's own `.env` address in step; to stop sharing,
   run `install\install.ps1 -Network no` as administrator. Library versions come from `constraints.txt`. Run it again after an update; it restarts the server.
3. Open CRMS from the icon. When there is no `.env` yet, a setup wizard opens instead of the sign-in window:

- **Main CRMS computer**: asks for the `postgres` password (used once, not saved), the data folder and the
  first admin, makes the bank key (save it to a USB stick), then creates the database, runs the migrations,
  creates the `crms_app` login with a random password, writes `.env` and starts the server.
- **Another office PC**: asks for the main PC's address and its `crms.crt`, tests the connection and
  writes `.env`. **Connect to a server…** on the sign-in window (and Settings) changes it later.

It never overwrites an existing `.env`. `python crms_desktop_app.py --setup` reopens it on a PC without one.
The manual steps below do the same by hand.

## Set up the database

Run these as the database owner (usually `postgres`):

```
createdb -U postgres crms_db
set CRMS_MIGRATE_DATABASE_URL=postgresql+psycopg://postgres:PASSWORD@127.0.0.1:5432/crms_db
alembic upgrade head
psql -U postgres -d crms_db -v ON_ERROR_STOP=1 -f create_app_role.sql
psql -U postgres -d crms_db -c "\password crms_app"
```

- `alembic upgrade head` creates or updates the tables (Alembic migrations in
  `migrations/versions/`; the first one, the baseline, runs `migrate_crms.sql`).
  It is safe to re-run, also on a database built before Alembic was added.
- A schema change is a new revision: `alembic revision -m "what changes"`, then
  write its `upgrade()`. Don't edit `migrate_crms.sql`.
- `create_app_role.sql` creates `crms_app`, the role the API uses. It can read
  and write rows but can't change the schema, TRUNCATE anything, or edit or
  delete audit records. Re-run it after a migration adds a table.

Copy `.env.example` to `.env` and put the `crms_app` password in `DATABASE_URL`.
Never commit `.env`.

On a new database, create the first admin once (it asks you to type the database name, and the password is hidden):

```
python scripts\create_admin.py
```

It refuses if an admin already exists. After that, the admin adds everyone else on the desktop app's **Users**
screen (only admins see it). New users get a temporary password and must change it at first sign-in.
Organizers and employees need an active area code: bring in the area list on the
**Import Excel** screen (or with `scripts/import_excel.py`), or add areas in the Areas box on the Users screen.

## Run the API

```
pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8000
```

## HTTPS on the office network

The API listens on `127.0.0.1` (plain HTTP, this PC only) unless told otherwise.
To serve other PCs, make a certificate once on the host PC with its name and fixed IP:

```
python scripts\make_cert.py HOSTPC 192.168.1.20
```

This writes `certs\crms.crt` and `certs\crms.key`. Keep the key on the host PC.
`scripts\run_api.cmd` refuses any address other than 127.0.0.1 without these files.
On each desktop PC, copy only `crms.crt` and set:

```
CRMS_API_URL=https://HOSTPC:8000
CRMS_API_CA=C:\CRMS\crms.crt
```

The desktop client refuses a plain `http://` address that is not on the same PC.

## Deploy on the host PC (Windows)

One-time install, as an administrator, in the folder the app will live in
(for example `C:\CRMS\app`):

```
git clone https://github.com/mahideme/crms-intake-station.git C:\CRMS\app
cd C:\CRMS\app
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env   (then fill in DATABASE_URL)
```

Set up the database as above, then create a Task Scheduler task:

- Name `CRMS API`; "Run whether user is logged on or not"; trigger "At startup".
- Action: start `C:\CRMS\app\scripts\run_api.cmd`. If other PCs must reach
  the API, add the argument `0.0.0.0` and allow port 8000 in Windows Firewall
  for the **Private** (LAN) profile only.
- Settings: untick "Stop the task if it runs longer than". The script itself
  restarts the API within 10 seconds if it stops or crashes.

Start it once by hand and open http://127.0.0.1:8000/health; it should say
`"status": "ok"`. Logs go to `C:\CRMS\app\logs\api.log`. To check the
restart, end the `python.exe` process in Task Manager: the log shows a restart
and `/health` answers again within about 10 seconds.

### Upgrade

1. Run a backup and `verify` (see Backups) and note the current version:
   `git rev-parse --short HEAD`.
2. Stop the API: `scripts\stop_api.cmd` (it must say "CRMS API stopped").
   Windows locks files in use, so nothing is updated while it runs.
3. `git switch main`, `git pull`, then `.venv\Scripts\pip install -r requirements.txt -c constraints.txt`
   (or run **Install CRMS.cmd** again, which does this).
4. First time past migration 0004 only: check the live data fits the new rules.
   `SELECT data_status, count(*) FROM annual_records GROUP BY 1;` should show
   only `imported`, `documents_received`, `verified`, `failed` or empty, and
   `SELECT child_id, reporting_year FROM annual_records GROUP BY 1, 2 HAVING count(*) > 1;`
   should show nothing. Fix any rows it lists before upgrading.
   Then `alembic upgrade head` (as the database owner, see Set up the database),
   then re-run `create_app_role.sql`. Both are safe to re-run.
   First time past migration 0005 only (bank numbers encrypted, see Bank details).
5. Start it: `schtasks /Run /TN "CRMS API"`, then check `/health`.

The API stops at start-up with a plain message if `DATABASE_URL` is missing or
the storage folders can't be written. It logs one JSON line per request to
`<CRMS_STORAGE_ROOT>\logs\crms-api.log` (10 files of 10 MB, oldest dropped;
set `CRMS_LOG_DIR` to move it). Each response has an `X-Request-ID` header; the
same ID is on the log line, so a reported error can be found.

### Bank details

Account numbers are stored encrypted (AES-256-GCM); screens show only the last
4 digits. Once, on the host PC:

1. `python scripts\encrypt_bank_numbers.py --new-key` prints a key. Put it in
   `.env` as `CRMS_BANK_KEY=...` and keep a second copy apart from the database
   backups (a USB stick in a locked drawer). **Without the key the numbers are
   lost**; with the key and a backup, anyone can read them.
2. After `alembic upgrade head` (0005) and after every accounts import, run
   `python scripts\encrypt_bank_numbers.py` as the database owner
   (`CRMS_MIGRATE_DATABASE_URL`). It encrypts any plain-text number and empties
   the plain column. The import does this itself when `CRMS_BANK_KEY` is set.

Without the key the API still runs; the Bank Check screen answers "Bank checks
are off". A number changes only when one person proposes it and another
approves it by typing the same full number from the bank book. A later accounts
import leaves any account that was checked or changed in the app as it is. An admin can see a full number with `POST /bank/{child}/reveal`
and a reason; each look is in the audit log.

### Dashboard and exports

The Dashboard screen shows, per area and region, how many children have this
year's record imported, documents received, verified or failed. Organizers and
admins can export a year as Excel (one row per child) or PDF (counts per area),
for their own areas only. Every export is stamped "CONFIDENTIAL" with who made it
and when, shows bank numbers masked, and is written to the audit log
(`EXPORT_CREATED`). PDF export needs `reportlab` (in requirements.txt, so step 3
of Upgrade installs it).

### Photo checks and duplicates

Verify Photos marks a pane "check: looks blurred / too dark / too bright" from a
quick image check (`crms/photo_quality.py`). It is advice only; the person still
decides. The Duplicates screen lists children of one area whose names are nearly
the same and whose birth dates don't disagree. An admin can merge the second into
the first: its years, documents and bank account move over, its ID then points to
the kept child (a later import follows it), and its status becomes Merged. A merge
is refused if both have a record for the same year or different bank accounts.

### Roll back

1. `scripts\stop_api.cmd`, then `git checkout <the version noted in step 1>`
   (this leaves `main`; the next upgrade's `git switch main` returns to it).
2. If the upgrade ran a database migration (`alembic history` shows one newer than
   the old version; for example 0002 changed every time column), the old code
   cannot use the new database: restore the backup taken in
   step 1 into a new database with `pg_restore`, point `DATABASE_URL` at it.
   Run `restore-drill` first if unsure the backup is good.
3. `schtasks /Run /TN "CRMS API"` and check `/health`.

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
