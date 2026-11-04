"""Authenticated shopping inquiry API. Submission never charges or places a purchase."""
import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from .models import Actor, ShoppingRequest, now
from .pangdonglai_catalog import BY_ID, catalog
from .service import Problem


class StrictInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Selection(StrictInput):
    product_id: str = Field(max_length=40)
    quantity: int = Field(ge=1, le=99, strict=True)
    note: str = Field(default='', max_length=200)


class ShoppingInput(StrictInput):
    items: list[Selection] = Field(min_length=1, max_length=100)
    contact: str = Field(min_length=2, max_length=120)
    delivery: Literal['pickup', 'shipping']
    address: str = Field(default='', max_length=300)
    note: str = Field(default='', max_length=1000)
    acknowledged: Literal[True]
    adult_confirmed: bool = Field(default=False, strict=True)

    @field_validator('items')
    @classmethod
    def validate_items(cls, items):
        ids = [item.product_id for item in items]
        if len(set(ids)) != len(ids) or any(i not in BY_ID for i in ids):
            raise ValueError('商品无效或重复')
        return items

    @model_validator(mode='after')
    def delivery_address(self):
        if any(BY_ID[item.product_id]['adult_only'] for item in self.items) and not self.adult_confirmed:
            raise ValueError('酒类商品仅面向年满18周岁的用户')
        if self.delivery == 'shipping' and len(self.address) < 5:
            raise ValueError('请填写收货地址')
        return self


class StatusInput(StrictInput):
    status: Literal['confirmed', 'completed', 'cancelled']


def install_shopping(app, db, auth):
    router = APIRouter(prefix='/api/v1/shopping')

    def member(actor=Depends(auth)):
        if actor.role not in {'member', 'admin'}:
            raise Problem('MEMBER_REQUIRED', '胖东来代购仅对注册登录用户开放', 403)
        return actor

    def serialize(row, name=None):
        result = {key: getattr(row, key) for key in (
            'id', 'items', 'contact', 'delivery', 'address', 'note', 'status', 'created_at', 'updated_at')}
        if name is not None:
            result['member_name'] = name
        return result

    @router.get('/catalog')
    def get_catalog(actor=Depends(member)):
        return catalog()

    @router.post('/requests', status_code=201)
    def submit(data: ShoppingInput, request: Request, actor=Depends(member)):
        key = request.headers.get('idempotency-key', '')
        if not 8 <= len(key) <= 128:
            raise Problem('KEY_REQUIRED', '请刷新页面后重新提交')
        payload_hash = hashlib.sha256(json.dumps(data.model_dump(), sort_keys=True).encode()).hexdigest()
        with db.write() as s:
            existing = s.scalar(select(ShoppingRequest).where(
                ShoppingRequest.user_id == actor.id, ShoppingRequest.idem_key == key))
            if existing:
                if existing.request_hash != payload_hash:
                    raise Problem('KEY_CONFLICT', '提交内容已变化，请重新提交', 409)
                return serialize(existing)
            items = [{**item.model_dump(), 'name': BY_ID[item.product_id]['name'],
                      'storage': BY_ID[item.product_id]['storage']} for item in data.items]
            row = ShoppingRequest(user_id=actor.id, idem_key=key, request_hash=payload_hash,
                                  items=items, contact=data.contact, delivery=data.delivery,
                                  address=data.address if data.delivery == 'shipping' else '', note=data.note)
            s.add(row)
            s.flush()
            return serialize(row)

    @router.get('/requests')
    def history(actor=Depends(member), all: bool = False, offset: int = Query(default=0, ge=0),
                status: Literal['pending', 'confirmed', 'completed', 'cancelled'] | None = None):
        if all and actor.role != 'admin':
            raise Problem('FORBIDDEN', '需要管理员权限', 403)
        with db.read() as s:
            query = select(ShoppingRequest, Actor.name).join(Actor, Actor.id == ShoppingRequest.user_id)
            if not all:
                query = query.where(ShoppingRequest.user_id == actor.id)
            if status is not None:
                query = query.where(ShoppingRequest.status == status)
            rows = s.execute(query.order_by(ShoppingRequest.created_at.desc(), ShoppingRequest.id.desc())
                             .offset(offset).limit(51)).all()
            return {'items': [serialize(row, name if all else None) for row, name in rows[:50]],
                    'next_offset': offset + 50 if len(rows) > 50 else None}

    @router.patch('/requests/{request_id}')
    def update_status(request_id: str, data: StatusInput, actor=Depends(member)):
        with db.write() as s:
            row = s.get(ShoppingRequest, request_id)
            if not row or (actor.role != 'admin' and row.user_id != actor.id):
                raise Problem('NOT_FOUND', '找不到这条需求', 404)
            if actor.role != 'admin' and (data.status != 'cancelled' or row.status != 'pending'):
                raise Problem('FORBIDDEN', '仅可撤回自己的待确认需求', 403)
            allowed = {'pending': {'confirmed', 'cancelled'}, 'confirmed': {'completed', 'cancelled'}}
            if data.status not in allowed.get(row.status, set()):
                raise Problem('STATUS_CONFLICT', '当前状态不能执行此操作，请刷新', 409)
            row.status, row.updated_at = data.status, now()
            s.flush()
            return serialize(row)

    app.include_router(router)
