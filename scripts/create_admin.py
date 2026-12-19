"""Create the FIRST admin account on a database that has no admin yet (run once, after migrations).

  python scripts\\create_admin.py

It shows which database it will write to (CRMS_DATABASE_URL, else DATABASE_URL, same as the API) and asks
you to type that database's name to confirm. The password is typed hidden and never shown or saved in
plain text. It refuses if any admin already exists: after that, admins create users in the app (Users screen).
"""

import getpass
import sys
import uuid
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
load_dotenv()


def create_first_admin(db, username: str, full_name: str, password: str):
    """Add the admin, or return why not (a string). The caller commits."""
    from fastapi import HTTPException
    from sqlalchemy import select

    from crms.db import User
    from crms.security import audit, check_new_password, hash_password

    username, full_name = username.strip(), full_name.strip()
    if not username or not full_name:
        return "User name and full name are required."
    if db.execute(select(User).where(User.role == "admin")).first():
        return "An admin already exists. Sign in as that admin and use the Users screen instead."
    if db.execute(select(User).where(User.username == username)).first():
        return f"The user name {username} is already taken."
    try:
        check_new_password(password, username)
    except HTTPException as exc:
        return str(exc.detail)
    user = User(user_id=str(uuid.uuid4()), username=username, full_name=full_name, role="admin",
                assigned_cluster=None, is_active=True, password_hash=hash_password(password),
                must_change_password=False)
    db.add(user)
    db.flush()
    audit(db, user.user_id, "USER_CREATED", "user", user.user_id, "role=admin (first admin, create_admin.py)")
    return user


def main() -> int:
    from crms.db import SessionLocal, engine

    print(f"This will add the first admin to database '{engine.url.database}' on {engine.url.host}.")
    if input("Type the database name to continue: ").strip() != engine.url.database:
        print("Stopped: the name didn't match. Nothing was changed.")
        return 1
    username = input("Admin user name: ")
    full_name = input("Full name: ")
    password = getpass.getpass("Password (at least 10 characters, hidden): ")
    if getpass.getpass("Type it again: ") != password:
        print("Stopped: the passwords don't match. Nothing was changed.")
        return 1
    with SessionLocal() as db:
        result = create_first_admin(db, username, full_name, password)
        if isinstance(result, str):
            print(f"Stopped: {result} Nothing was changed.")
            return 1
        db.commit()
    print(f"Done. Sign in to the desktop app as {username.strip()}, then add the other users on the Users screen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
