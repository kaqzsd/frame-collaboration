"""Self-service account changes; no administrator password-reset back door."""
import asyncio

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select

from .models import Account, Actor, LoginSession
from .service import Problem


def login_identity(s, username, settings):
    account = s.scalar(select(Account).where(Account.username == username))
    if account:
        return s.get(Actor, account.user_id), account.password_hash
    if username == settings.admin_username.lower():
        actor = s.scalar(select(Actor).where(Actor.role == 'admin'))
        # Once the administrator sets credentials, the bootstrap environment password stops working.
        if actor is None or s.get(Account, actor.id) is None:
            return actor, settings.admin_password_hash
    return None, None


class ChangeAccount(BaseModel):
    model_config = ConfigDict(extra='forbid')
    current_password: str = Field(min_length=1, max_length=512)
    username: str = Field(pattern=r'^[A-Za-z0-9_]{3,32}$')
    new_password: str | None = Field(default=None, min_length=8, max_length=128)


def install_accounts(app, db, settings, auth, session_response, throttle):
    @app.post('/api/v1/account')
    async def change_account(data: ChangeAccount, request: Request, actor=Depends(auth)):
        if actor.role not in {'member', 'admin'}:
            raise Problem('LOGIN_REQUIRED', '请先登录正式账户', 403)
        throttle(('account-change', actor.id), 5, 900)
        with db.read() as s:
            account = s.get(Account, actor.id)
            old_hash = account.password_hash if account else settings.admin_password_hash if actor.role == 'admin' else ''
        try:
            await asyncio.to_thread(PasswordHasher().verify, old_hash, data.current_password)
        except (VerificationError, ValueError):
            raise Problem('PASSWORD_INCORRECT', '当前密码不正确', 403) from None
        username = data.username.lower()
        hashed = await asyncio.to_thread(PasswordHasher().hash, data.new_password) if data.new_password else old_hash
        with db.write() as s:
            account = s.get(Account, actor.id)
            if account and account.password_hash != old_hash:
                raise Problem('ACCOUNT_CHANGED', '账户已在其他页面修改，请重新登录', 409)
            other = s.scalar(select(Account).where(Account.username == username, Account.user_id != actor.id))
            if other or actor.role != 'admin' and username == settings.admin_username.lower():
                raise Problem('USERNAME_UNAVAILABLE', '此用户名已被使用', 409)
            if account:
                account.username, account.password_hash = username, hashed
            else:
                s.add(Account(user_id=actor.id, username=username, password_hash=hashed))
            actor = s.get(Actor, actor.id)
            actor.name = username
            s.execute(delete(LoginSession).where(LoginSession.user_id == actor.id))
        return session_response(actor)
