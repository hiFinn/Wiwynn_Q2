import csv
import io
import json
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from pydantic import ValidationError
from sqlalchemy import Integer, String, cast, extract, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.db import engine, get_session
from app.models import AuditLog, DataRecord, RealtimeEvent, User
from app.schemas import (AuditOut, CategoryStats, EventOut, ImportOut, Page, RecordCreate,
                         RecordOut, RecordPatch, Register, StatsOut, TokenOut, TrendOut, UserOut, UserPatch)
from app.security import create_token, get_current_user, hash_password, require_admin, require_writer, verify_password

router = APIRouter(prefix="/api/v1")


def audit(session: AsyncSession, action: str, actor: User | None = None, detail: str = "", level: str = "INFO"):
    session.add(AuditLog(action=action, actor_id=actor.id if actor else None, detail=detail[:1000], level=level))


class LoginLimiter:
    """Bounded single-worker rate limiter; passwords and tokens are never stored."""

    def __init__(self):
        self.attempts = OrderedDict()

    def check(self, key: str):
        now = time.monotonic()
        count, since = self.attempts.get(key, (0, now))
        if now - since >= 60:
            count, since = 0, now
        if count >= 10:
            raise HTTPException(429, "Too many authentication attempts; retry in one minute", headers={"Retry-After": "60"})
        self.attempts[key] = (count + 1, since)
        self.attempts.move_to_end(key)
        if len(self.attempts) > 10000:
            self.attempts.popitem(last=False)


login_limiter = LoginLimiter()


@router.post("/auth/register", response_model=UserOut, status_code=201, tags=["Authentication"])
async def register(body: Register, request: Request, session: AsyncSession = Depends(get_session)):
    login_limiter.check("register:" + (request.client.host if request.client else "unknown"))
    if await session.scalar(select(User.id).where(User.username == body.username)):
        raise HTTPException(409, "Username already exists")
    user = User(username=body.username, password_hash=await hash_password(body.password), role="user")
    session.add(user)
    try:
        await session.flush()
        audit(session, "user.register", user)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "Username already exists") from exc
    return user


@router.post("/auth/token", response_model=TokenOut, tags=["Authentication"])
async def login(request: Request, form: OAuth2PasswordRequestForm = Depends(), session: AsyncSession = Depends(get_session)):
    username = form.username.strip().lower()
    if len(username) > 64 or len(form.password) > 128:
        raise HTTPException(401, "Incorrect username or password")
    login_limiter.check("login:" + (request.client.host if request.client else "unknown") + ":" + username)
    user = await session.scalar(select(User).where(User.username == username))
    verified = await verify_password(form.password, user.password_hash if user else None)
    if user is None or not verified or not user.is_active:
        audit(session, "auth.login_failed", detail="Authentication rejected", level="WARNING")
        await session.commit()
        raise HTTPException(401, "Incorrect username or password", headers={"WWW-Authenticate": "Bearer"})
    audit(session, "auth.login", user)
    await session.commit()
    return {"access_token": create_token(user), "token_type": "bearer", "user": UserOut.model_validate(user)}


@router.post("/auth/logout", status_code=204, tags=["Authentication"])
async def logout(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    # Invalidate every issued token for this user, including active WebSockets.
    user = await session.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    user.token_version += 1
    audit(session, "auth.logout", user)
    await session.commit()
    return Response(status_code=204)


@router.get("/users/me", response_model=UserOut, tags=["Users"])
async def me(user: User = Depends(get_current_user)):
    return user


class Filters:
    def __init__(self, category: str | None = Query(default=None, max_length=64),
                 start: datetime | None = None, end: datetime | None = None,
                 q: str | None = Query(default=None, max_length=200)):
        self.category = category
        self.start = self._utc(start)
        self.end = self._utc(end)
        self.q = q
        if self.start and self.end and self.start > self.end:
            raise HTTPException(422, "start must be earlier than or equal to end")

    @staticmethod
    def _utc(value):
        if value is not None and value.tzinfo is None:
            raise HTTPException(422, "Time filters must include a timezone")
        return value.astimezone(timezone.utc) if value else None

    def conditions(self, model=DataRecord):
        result = []
        if self.category:
            result.append(model.category == self.category)
        if self.start:
            result.append(model.timestamp >= self.start)
        if self.end:
            result.append(model.timestamp <= self.end)
        if self.q:
            result.append(model.title.contains(self.q, autoescape=True))
        return result


@router.get("/records", response_model=Page[RecordOut], tags=["Records"])
async def records(filters: Filters = Depends(), page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
                  sort_by: Literal["timestamp", "value", "title"] = "timestamp", order: Literal["asc", "desc"] = "desc",
                  user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    where = filters.conditions()
    total = await session.scalar(select(func.count(DataRecord.id)).where(*where))
    column = getattr(DataRecord, sort_by)
    ordered = column.asc() if order == "asc" else column.desc()
    items = (await session.scalars(select(DataRecord).where(*where).order_by(ordered, DataRecord.id.desc())
                                  .offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [RecordOut.model_validate(row) for row in items], "total": total, "page": page, "page_size": page_size}


@router.post("/records", response_model=RecordOut, status_code=201, tags=["Records"])
async def create_record(body: RecordCreate, user: User = Depends(require_writer), session: AsyncSession = Depends(get_session)):
    row = DataRecord(**body.model_dump(), owner_id=user.id)
    session.add(row)
    await session.flush()
    audit(session, "record.create", user, f"record_id={row.id}")
    await session.commit()
    return row


def parse_import(content: bytes, filename: str) -> list[RecordCreate]:
    try:
        decoded = content.decode("utf-8-sig")
        if filename.lower().endswith(".csv"):
            reader = csv.DictReader(io.StringIO(decoded))
            if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
                raise ValueError("CSV headers must be present and unique")
            if not {"title", "value", "category"}.issubset(reader.fieldnames):
                raise ValueError("CSV requires title, value and category columns")
            records = []
            for index, row in enumerate(reader, start=1):
                if index > settings.import_max_rows:
                    raise ValueError(f"Import limit is {settings.import_max_rows} rows")
                if row.get("timestamp") == "":
                    row.pop("timestamp")
                records.append(row)
        elif filename.lower().endswith(".json"):
            records = json.loads(decoded)
            if not isinstance(records, list):
                raise ValueError("JSON must contain an array of record objects")
        else:
            raise ValueError("Only .csv and .json files are supported")
        if not records:
            raise ValueError("Import file has no records")
        if len(records) > settings.import_max_rows:
            raise ValueError(f"Import limit is {settings.import_max_rows} rows")
        result = []
        for index, row in enumerate(records, start=1):
            try:
                result.append(RecordCreate.model_validate(row))
            except ValidationError as exc:
                errors = [{"field": ".".join(map(str, error["loc"])), "message": error["msg"]} for error in exc.errors()]
                raise HTTPException(422, {"row": index, "errors": errors}) from exc
        return result
    except (UnicodeError, json.JSONDecodeError, csv.Error, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/records/import", response_model=ImportOut, status_code=201, tags=["Records"])
async def import_records(file: UploadFile = File(...), user: User = Depends(require_writer), session: AsyncSession = Depends(get_session)):
    try:
        content = await file.read(settings.import_max_bytes + 1)
    finally:
        await file.close()
    if len(content) > settings.import_max_bytes:
        raise HTTPException(413, f"File limit is {settings.import_max_bytes} bytes")
    parsed = await run_in_threadpool(parse_import, content, file.filename or "")
    session.add_all([DataRecord(**item.model_dump(), owner_id=user.id) for item in parsed])
    audit(session, "record.import", user, f"rows={len(parsed)}")
    await session.commit()
    return {"imported": len(parsed)}


async def find_record(record_id: int, session: AsyncSession, lock: bool = False):
    query = select(DataRecord).where(DataRecord.id == record_id)
    if lock:
        query = query.with_for_update()
    row = await session.scalar(query)
    if row is None:
        raise HTTPException(404, "Record not found")
    return row


def check_owner(row: DataRecord, user: User):
    if user.role != "admin" and row.owner_id != user.id:
        raise HTTPException(403, "Only the creator or an administrator can modify this record")


@router.get("/records/{record_id}", response_model=RecordOut, tags=["Records"])
async def get_record(record_id: int, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    return await find_record(record_id, session)


@router.patch("/records/{record_id}", response_model=RecordOut, tags=["Records"])
async def update_record(record_id: int, body: RecordPatch, user: User = Depends(require_writer), session: AsyncSession = Depends(get_session)):
    row = await find_record(record_id, session, lock=True)
    check_owner(row, user)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    audit(session, "record.update", user, f"record_id={row.id}")
    await session.commit()
    return row


@router.delete("/records/{record_id}", status_code=204, tags=["Records"])
async def delete_record(record_id: int, user: User = Depends(require_writer), session: AsyncSession = Depends(get_session)):
    row = await find_record(record_id, session, lock=True)
    check_owner(row, user)
    await session.delete(row)
    audit(session, "record.delete", user, f"record_id={record_id}")
    await session.commit()
    return Response(status_code=204)


def stat_columns():
    return (func.count(DataRecord.id).label("count"), func.coalesce(func.sum(DataRecord.value), 0).label("total"),
            func.avg(DataRecord.value).label("average"), func.min(DataRecord.value).label("minimum"),
            func.max(DataRecord.value).label("maximum"))


@router.get("/analytics/summary", response_model=StatsOut, tags=["Analytics"])
async def summary(filters: Filters = Depends(), user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    result = (await session.execute(select(*stat_columns()).where(*filters.conditions()))).mappings().one()
    return dict(result)


@router.get("/analytics/categories", response_model=list[CategoryStats], tags=["Analytics"])
async def categories(filters: Filters = Depends(), user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    result = (await session.execute(select(DataRecord.category, *stat_columns()).where(*filters.conditions())
                                   .group_by(DataRecord.category).order_by(DataRecord.category))).mappings().all()
    return [dict(row) for row in result]


@router.get("/analytics/trends", response_model=list[TrendOut], tags=["Analytics"])
async def trends(filters: Filters = Depends(), user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    """Aggregate the entire filtered range, adapting calendar intervals to at most 5,000 buckets.

    Each point reports its interval: hour, day, month, year, or decade (UTC).
    Long ranges use coarser intervals instead of silently dropping older records.
    """
    first, last = (await session.execute(select(func.min(DataRecord.timestamp), func.max(DataRecord.timestamp))
                                        .where(*filters.conditions()))).one()
    if first is None:
        return []
    hours = int((last.replace(minute=0, second=0, microsecond=0)
                 - first.replace(minute=0, second=0, microsecond=0)).total_seconds() // 3600) + 1
    days = (last.date() - first.date()).days + 1
    months = (last.year - first.year) * 12 + last.month - first.month + 1
    interval = ("hour" if hours <= 5000 else "day" if days <= 5000 else "month" if months <= 5000
                else "year" if last.year - first.year + 1 <= 5000 else "decade")
    formats = {"hour": "%Y-%m-%dT%H:00:00Z", "day": "%Y-%m-%dT00:00:00Z",
               "month": "%Y-%m-01T00:00:00Z", "year": "%Y-01-01T00:00:00Z"}
    if interval == "decade":
        decade = cast(func.floor(extract("year", DataRecord.timestamp) / 10) * 10, Integer)
        bucket = cast(decade, String) + "-01-01T00:00:00Z"
    elif engine.dialect.name == "sqlite":
        bucket = func.strftime(formats[interval], DataRecord.timestamp)
    else:
        bucket = func.date_format(DataRecord.timestamp, formats[interval])
    query = select(bucket.label("timestamp"), func.count(DataRecord.id).label("count"),
                   func.sum(DataRecord.value).label("total"), func.avg(DataRecord.value).label("average"))
    result = (await session.execute(query.where(*filters.conditions()).group_by(bucket).order_by(bucket))).mappings().all()
    return [dict(row, interval=interval) for row in result]


def build_workbook(rows: list[dict]) -> io.BytesIO:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    headers = ["id", "title", "value", "category", "timestamp_utc", "owner_id"]
    sheet.append(headers)
    for row in rows:
        sheet.append([row["id"], row["title"], row["value"], row["category"], row["timestamp"].isoformat(), row["owner_id"]])
        # Explicit string cells prevent imported titles/categories becoming Excel formulas.
        for column in (2, 4, 5):
            sheet.cell(sheet.max_row, column).data_type = "s"
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="174A63")
    for column, width in {"A": 12, "B": 36, "C": 18, "D": 22, "E": 34, "F": 12}.items():
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    return buffer


@router.get("/analytics/export", tags=["Analytics"])
async def export(filters: Filters = Depends(), user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    count = await session.scalar(select(func.count(DataRecord.id)).where(*filters.conditions()))
    if count > settings.export_max_rows:
        raise HTTPException(422, f"Export limit is {settings.export_max_rows} rows; narrow the filters")
    rows = (await session.scalars(select(DataRecord).where(*filters.conditions()).order_by(DataRecord.timestamp, DataRecord.id)
                                 .limit(settings.export_max_rows + 1))).all()
    if len(rows) > settings.export_max_rows:
        raise HTTPException(422, "Export limit exceeded; narrow the filters")
    buffer = await run_in_threadpool(build_workbook, [RecordOut.model_validate(row).model_dump() for row in rows])
    return StreamingResponse(buffer, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": 'attachment; filename="analytics.xlsx"'})


@router.get("/users", response_model=Page[UserOut], tags=["Administration"])
async def users(page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
                admin: User = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    count = await session.scalar(select(func.count(User.id)))
    rows = (await session.scalars(select(User).order_by(User.id).offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [UserOut.model_validate(row) for row in rows], "total": count, "page": page, "page_size": page_size}


@router.patch("/users/{user_id}", response_model=UserOut, tags=["Administration"])
async def patch_user(user_id: int, body: UserPatch, admin: User = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    # Serialize account permission changes in deterministic order, including caller revalidation.
    locked = (await session.scalars(select(User).order_by(User.id).with_for_update().execution_options(populate_existing=True))).all()
    by_id = {user.id: user for user in locked}
    caller = by_id.get(admin.id)
    if caller is None or caller.role != "admin" or not caller.is_active:
        raise HTTPException(403, "Administrator access required")
    target = by_id.get(user_id)
    if target is None:
        raise HTTPException(404, "User not found")
    if user_id == admin.id and ((body.role is not None and body.role != "admin") or body.is_active is False):
        raise HTTPException(409, "Administrators cannot demote or deactivate themselves")
    changes = body.model_dump(exclude_unset=True)
    if target.role == "admin" and target.is_active and (changes.get("role", target.role) != "admin" or changes.get("is_active") is False):
        if sum(user.role == "admin" and user.is_active for user in locked) <= 1:
            raise HTTPException(409, "At least one active administrator is required")
    changed = any(getattr(target, key) != value for key, value in changes.items())
    for key, value in changes.items():
        setattr(target, key, value)
    if changed:
        target.token_version += 1
    audit(session, "user.permissions", admin, f"user_id={user_id}, role={target.role}, active={target.is_active}")
    await session.commit()
    return target


@router.get("/admin/logs", response_model=Page[AuditOut], tags=["Administration"])
async def logs(page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
               level: Literal["INFO", "WARNING", "ERROR"] | None = None, action: str | None = Query(default=None, max_length=64),
               start: datetime | None = None, end: datetime | None = None,
               admin: User = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    where = []
    start, end = Filters._utc(start), Filters._utc(end)
    if start and end and start > end:
        raise HTTPException(422, "start must be earlier than or equal to end")
    if level:
        where.append(AuditLog.level == level)
    if action:
        where.append(AuditLog.action == action)
    if start:
        where.append(AuditLog.timestamp >= start)
    if end:
        where.append(AuditLog.timestamp <= end)
    count = await session.scalar(select(func.count(AuditLog.id)).where(*where))
    rows = (await session.scalars(select(AuditLog).where(*where).order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
                                 .offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [AuditOut.model_validate(row) for row in rows], "total": count, "page": page, "page_size": page_size}


@router.get("/admin/database", tags=["Administration"])
async def database_status(request: Request, admin: User = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    started = time.perf_counter()
    counts = {}
    for label, model in (("users", User), ("records", DataRecord), ("realtime_events", RealtimeEvent), ("audit_logs", AuditLog)):
        counts[label] = await session.scalar(select(func.count(model.id)))
    result = {"status": "healthy", "dialect": engine.dialect.name,
              "pool": engine.pool.status(), "latency_ms": round((time.perf_counter() - started) * 1000, 2), "counts": counts}
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is not None and hasattr(runtime, "status"):
        result["realtime"] = runtime.status()
    return result


@router.get("/admin/realtime-history", response_model=Page[EventOut], tags=["Administration"])
async def realtime_history(filters: Filters = Depends(), page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
                           anomaly: bool | None = None, order: Literal["asc", "desc"] = "desc",
                           admin: User = Depends(require_admin), session: AsyncSession = Depends(get_session)):
    where = filters.conditions(RealtimeEvent)
    if anomaly is not None:
        where.append(RealtimeEvent.anomaly == anomaly)
    count = await session.scalar(select(func.count(RealtimeEvent.id)).where(*where))
    ordering = RealtimeEvent.timestamp.asc() if order == "asc" else RealtimeEvent.timestamp.desc()
    rows = (await session.scalars(select(RealtimeEvent).where(*where).order_by(ordering, RealtimeEvent.id)
                                 .offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [EventOut.model_validate(row) for row in rows], "total": count, "page": page, "page_size": page_size}
