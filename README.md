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
