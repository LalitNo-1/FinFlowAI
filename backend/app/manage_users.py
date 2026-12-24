"""Create FinFlow users and link them to Microsoft Entra ID people (run by an operator with database access).

  python -m app.manage_users add --email a.khan@bank.example --name "A Khan" --role ADMIN --password
  python -m app.manage_users set-password --email a.khan@bank.example

  python -m app.manage_users add --email a.khan@bank.example --name "A Khan" --role ANALYST --object-id <Entra object ID>
  python -m app.manage_users link --email a.khan@bank.example --object-id <Entra object ID>
  python -m app.manage_users deactivate --email a.khan@bank.example

Passwords are typed at a prompt, never on the command line, and work only with AUTH_MODE=local.
The object ID is on the person's page in the Entra admin centre. Every change is written to the audit log.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.azure import load_keyvault_secrets
from app.core.security import Role, hash_password
from app.models import IdentityLink, User
from app.services.audit import Actor, record_audit

NO_PASSWORD = "!"  # not a valid hash, so password sign-in can never succeed for this user


def ask_password() -> str:
    pw = getpass.getpass("New password (12 characters or more): ")
    if len(pw) < 12:
        raise SystemExit("The password must have at least 12 characters")
    if len(pw.encode()) > 72:
        raise SystemExit("The password must be at most 72 bytes")
    if getpass.getpass("Repeat the password: ") != pw:
        raise SystemExit("The passwords do not match")
    return hash_password(pw)


async def _user(db: AsyncSession, email: str) -> User:
    user = (await db.execute(select(User).where(User.email == email.lower()))).scalar_one_or_none()
    if user is None:
        raise SystemExit(f"No FinFlow user with email {email}")
    return user


async def link(db: AsyncSession, user: User, directory_id: str, object_id: str) -> None:
    object_id = str(uuid.UUID(object_id))
    taken = (await db.execute(select(IdentityLink).where(IdentityLink.directory_id == directory_id,
                                                         IdentityLink.object_id == object_id))).scalar_one_or_none()
    if taken is not None and taken.user_id != user.id:
        raise SystemExit("That Entra identity is already linked to another FinFlow user")
    await db.execute(delete(IdentityLink).where(IdentityLink.user_id == user.id))
    db.add(IdentityLink(user_id=user.id, directory_id=directory_id, object_id=object_id))
    await record_audit(db, actor=Actor.system("manage_users"), action="IDENTITY_LINKED", entity_type="user", entity_id=user.id,
                       new_state={"directory_id": directory_id, "object_id": object_id})


async def run(args: argparse.Namespace, db: AsyncSession, directory_id: str | None) -> str:
    if getattr(args, "object_id", None) and not directory_id:
        raise SystemExit("Set ENTRA_TENANT_ID before linking identities")
    if args.command == "add":
        user = User(email=args.email.lower(), full_name=args.name, role=Role(args.role).value, hashed_password=ask_password() if args.password else NO_PASSWORD)
        db.add(user)
        await db.flush()
        await record_audit(db, actor=Actor.system("manage_users"), action="USER_CREATED", entity_type="user", entity_id=user.id,
                           new_state={"role": user.role})
        if args.object_id:
            await link(db, user, str(directory_id), args.object_id)
    elif args.command == "set-password":
        user = await _user(db, args.email)
        user.hashed_password = ask_password()
        await record_audit(db, actor=Actor.system("manage_users"), action="PASSWORD_SET", entity_type="user", entity_id=user.id)
    elif args.command == "link":
        user = await _user(db, args.email)
        await link(db, user, str(directory_id), args.object_id)
    else:
        user = await _user(db, args.email)
        user.is_active = False  # takes effect on the next request: sessions are checked against the user record
        await record_audit(db, actor=Actor.system("manage_users"), action="USER_DEACTIVATED", entity_type="user", entity_id=user.id)
    await db.commit()
    return f"{args.command}: {user.email} ({user.role})"


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.manage_users", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("--name", required=True)
    add.add_argument("--role", required=True, choices=[r.value for r in Role])
    add.add_argument("--object-id")
    add.add_argument("--password", action="store_true", help="ask for a password (local sign-in)")
    lk = sub.add_parser("link")
    lk.add_argument("--object-id", required=True)
    for sp in (add, lk, sub.add_parser("set-password"), sub.add_parser("deactivate")):
        sp.add_argument("--email", required=True)
    return p


async def main() -> None:
    args = parser().parse_args()
    load_keyvault_secrets()
    from app.core.config import get_settings
    from app.database.session import dispose_engine, get_session_factory

    async with get_session_factory()() as db:
        print(await run(args, db, get_settings().entra_tenant_id))
    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
