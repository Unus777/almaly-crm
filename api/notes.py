"""Strictly private per-employee personal notes. Even directors see only their own."""

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from api.access import Session, session

router = APIRouter(prefix="/api/notes", tags=["notes"])
User = Annotated[Session, Depends(session, scope="function")]


class NoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: Annotated[str, Field(max_length=200)] = ""
    body: Annotated[str, Field(min_length=1, max_length=8000)]
    pinned: bool = False
    note_date: date | None = None


class NoteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: Annotated[str, Field(max_length=200)] | None = None
    body: Annotated[str, Field(min_length=1, max_length=8000)] | None = None
    pinned: bool | None = None
    note_date: date | None = None


class NoteOut(BaseModel):
    id: UUID
    title: str
    body: str
    pinned: bool
    created_at: datetime
    updated_at: datetime
    note_date: date | None = None


@router.get("", response_model=list[NoteOut])
def list_notes(s: User):
    return s.db.execute(
        """SELECT id, title, body, pinned, created_at, updated_at, note_date
           FROM user_notes
           WHERE staff_id = %s
           ORDER BY pinned DESC, updated_at DESC, id DESC""",
        (s.id,),
    ).fetchall()


@router.post("", status_code=201, response_model=NoteOut)
def create_note(body: NoteCreate, s: User):
    row = s.db.execute(
        """INSERT INTO user_notes (staff_id, title, body, pinned, note_date)
           VALUES (%s, %s, %s, %s, %s)
           RETURNING id, title, body, pinned, created_at, updated_at, note_date""",
        (s.id, body.title, body.body, body.pinned, body.note_date),
    ).fetchone()
    return row


@router.patch("/{key}", response_model=NoteOut)
def update_note(key: UUID, body: NoteUpdate, s: User):
    fields = body.model_dump(exclude_unset=True)
    if not fields:
        row = s.db.execute(
            """SELECT id, title, body, pinned, created_at, updated_at, note_date
               FROM user_notes WHERE id = %s AND staff_id = %s""",
            (key, s.id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "not_found")
        return row
    sets = ", ".join(f"{k} = %({k})s" for k in fields) + ", updated_at = now()"
    row = s.db.execute(
        f"""UPDATE user_notes SET {sets}
            WHERE id = %(id)s AND staff_id = %(staff_id)s
            RETURNING id, title, body, pinned, created_at, updated_at, note_date""",
        {**fields, "id": key, "staff_id": s.id},
    ).fetchone()
    if not row:
        raise HTTPException(404, "not_found")
    return row


@router.delete("/{key}", status_code=204)
def delete_note(key: UUID, s: User):
    row = s.db.execute(
        "DELETE FROM user_notes WHERE id = %s AND staff_id = %s RETURNING id",
        (key, s.id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "not_found")
    return Response(status_code=204)
