"""Create the first administrator account (or any account) from the command line.

The web page's customer management needs an administrator to sign in; on a fresh deployment
either use the shared WEB_ACCESS_TOKEN, or create an administrator here. The password is
asked for interactively (never pass it on the command line: it would end up in shell history).

Usage:
  python scripts/create_account.py --username boss --admin
  python scripts/create_account.py --username alice --workspace w_1234567890 --name 小李
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.accounts import store
from services.accounts.context import DEFAULT_WORKSPACE


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--username", required=True)
    ap.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="工作区 id（默认：默认工作区）")
    ap.add_argument("--name", default="", help="显示名")
    ap.add_argument("--admin", action="store_true", help="平台管理员（管理客户、账号和额度）")
    args = ap.parse_args()

    password = getpass.getpass("密码：")
    if password != getpass.getpass("再输一遍："):
        print("两次输入的密码不一样", file=sys.stderr)
        return 1
    try:
        user = await store.create_user(
            args.username, password, workspace_id=args.workspace, display_name=args.name, is_admin=args.admin
        )
    except store.AccountError as exc:
        print(f"没有创建：{exc}", file=sys.stderr)
        return 1
    role = "管理员" if user["is_admin"] else "成员"
    print(f"已创建{role}账号 {user['username']}（工作区：{user['workspace_name']}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
