from datetime import datetime
from uuid import UUID, uuid4
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, HttpUrl, field_validator
from .db import transaction as connect


class Invitation(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=2000)
    category: Literal['Activity', 'Social', 'Club', 'Academic', 'Other']
    location: str = Field(min_length=1, max_length=200)
    starts_at: datetime
    link: HttpUrl | None = None
    idempotency_key: UUID

    @field_validator('title', 'description', 'location')
    @classmethod
    def visible(cls, value):
        if not value.strip():
            raise ValueError('Enter visible text.')
        return value.strip()

    @field_validator('starts_at')
    @classmethod
    def timezone_required(cls, value):
        if value.tzinfo is None:
            raise ValueError('Include a time zone.')
        return value


def routes(session_user):
    router = APIRouter(prefix='/api/invitations')
    select = 'SELECT i.*,u.username FROM invitations i JOIN users u ON u.id=i.user_id'

    @router.get('')
    def listing(page: int = Query(1, ge=1), page_size: int = Query(12, ge=1, le=50), upcoming: bool = False, user=Depends(session_user)):
        with connect() as c:
            where = ' WHERE i.starts_at > now()' if upcoming else ''
            total = c.execute('SELECT count(*) AS n FROM invitations i' + where).fetchone()['n']
            items = c.execute(select + where + ' ORDER BY i.created_at DESC,i.id DESC LIMIT %s OFFSET %s', (page_size, (page-1)*page_size)).fetchall()
        return {'items': items, 'total': total}

    @router.post('', status_code=201)
    def publish(body: Invitation, user=Depends(session_user)):
        values = (body.title, body.description, body.category, body.location, body.starts_at, str(body.link) if body.link else None)
        with connect() as c:
            row = c.execute('INSERT INTO invitations(id,user_id,title,description,category,location,starts_at,link,idempotency_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(user_id,idempotency_key) DO NOTHING RETURNING id', (uuid4(), user['id'], *values, body.idempotency_key)).fetchone()
            if not row:
                row = c.execute('SELECT * FROM invitations WHERE user_id=%s AND idempotency_key=%s', (user['id'], body.idempotency_key)).fetchone()
                if tuple(row[key] for key in ('title','description','category','location','starts_at','link')) != values:
                    raise HTTPException(409, 'This submission key was already used for a different invitation.')
            return c.execute(select + ' WHERE i.id=%s', (row['id'],)).fetchone()

    @router.delete('/{invitation_id}', status_code=204)
    def remove(invitation_id: UUID, user=Depends(session_user)):
        with connect() as c:
            row = c.execute('SELECT user_id FROM invitations WHERE id=%s FOR UPDATE', (invitation_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'Invitation not found.')
            if row['user_id'] != user['id'] and user['role'] != 'admin':
                raise HTTPException(403, 'Only the author or an administrator can remove this invitation.')
            c.execute('DELETE FROM invitations WHERE id=%s', (invitation_id,))
        return Response(status_code=204)

    return router
