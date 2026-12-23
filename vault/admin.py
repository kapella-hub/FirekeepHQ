"""Set or reset the vault password, on the Keep's own host only.

    docker compose exec cortex-api python -m vault.admin set-password     (asks twice, hidden)
    ... | docker compose exec -T cortex-api python -m vault.admin set-password --stdin

`deploy/firekeep-admin vault-password set` wraps this. Being able to run it already means being able to
read VAULT_KEY, so it asks for nothing more.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from vault import activity, human
from vault.config import get_vault_settings


async def _set(password: str) -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(get_vault_settings().REDIS_URL, decode_responses=True)
    try:
        await human.set_from_host(client, password)
        await activity.record(client, "password_set_on_host")
    finally:
        await client.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vault.admin")
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("set-password", help="set or reset the vault password")
    cmd.add_argument("--stdin", action="store_true", help="read the password from standard input")
    args = parser.parse_args(argv)
    if args.stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass(f"New vault password (at least {human.MIN_CHARS} characters): ")
        if getpass.getpass("Again: ") != password:
            print("The two did not match. Nothing was changed.", file=sys.stderr)
            return 1
    try:
        asyncio.run(_set(password))
    except human.PasswordError as exc:
        print(f"Not set: {exc}.", file=sys.stderr)
        return 1
    print("Vault password set. Use it in the dashboard's Vault tab to reveal or set up secrets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
