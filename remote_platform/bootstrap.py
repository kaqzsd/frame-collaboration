"""Create local credentials without writing passwords into shell history."""
import argparse
import getpass
import os
from pathlib import Path
import secrets

from argon2 import PasswordHasher


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()
    target = Path(".env")
    if target.exists():
        raise SystemExit(".env already exists; refusing to overwrite credentials")
    password = secrets.token_urlsafe(18) if args.development else getpass.getpass("管理员密码（至少 12 位）: ")
    if len(password) < 12:
        raise SystemExit("Password must contain at least 12 characters")
    token = secrets.token_urlsafe(48)
    content = (
        "PLATFORM_ORIGIN=http://127.0.0.1:8000\nPLATFORM_SECURE_COOKIES=false\n"
        f"PLATFORM_ADMIN_PASSWORD_HASH='{PasswordHasher().hash(password)}'\n"
        f"PLATFORM_WORKER_TOKEN={token}\nGPU_WORKER_TOKEN={token}\n"
    )
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write(content)
    if args.development:
        Path("runtime").mkdir(exist_ok=True)
        fd = os.open("runtime/administrator.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as file:
            file.write("用户名：admin\n密码：" + password + "\n仅供本地开发，部署前自行设置密码。\n")
    print("Created private .env" + (" and runtime/administrator.txt" if args.development else ""))


if __name__ == "__main__":
    main()
