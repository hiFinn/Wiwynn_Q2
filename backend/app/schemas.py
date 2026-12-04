from datetime import datetime, timezone
import re
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.db import utcnow

Role = Literal["admin", "user", "viewer"]
Title = Annotated[str, Field(min_length=1, max_length=200)]
Category = Annotated[str, Field(min_length=1, max_length=64)]
FiniteValue = Annotated[float, Field(allow_inf_nan=False, ge=-1e15, le=1e15)]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Register(InputModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=12, max_length=128)

    @field_validator("username", mode="before")
    @classmethod
    def normalize_username(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("password")
    @classmethod
    def meaningful_password(cls, value):
        if not value.strip():
            raise ValueError("Password cannot consist only of whitespace")
        return value


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    role: Role
    is_active: bool
    created_at: datetime


class UserPatch(InputModel):
    role: Role | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def no_null_values(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide at least one non-null field")
        return self


class RecordCreate(InputModel):
    title: Title
    value: FiniteValue
    category: Category
    timestamp: datetime = Field(default_factory=utcnow)

    @field_validator("title", "category")
    @classmethod
    def printable_text(cls, value):
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value):
            raise ValueError("Control characters are not allowed")
        return value

    @field_validator("value", mode="before")
    @classmethod
    def numeric_value(cls, value):
        if isinstance(value, bool):
            raise ValueError("value must be a number, not a boolean")
        return value

    @field_validator("timestamp")
    @classmethod
    def utc_timestamp(cls, value):
        if value.tzinfo is None:
            raise ValueError("timestamp must include a timezone, e.g. Z or +08:00")
        return value.astimezone(timezone.utc)


class RecordPatch(InputModel):
    title: Title | None = None
    value: FiniteValue | None = None
    category: Category | None = None
    timestamp: datetime | None = None

    @field_validator("title", "category")
    @classmethod
    def printable_text(cls, value):
        return RecordCreate.printable_text(value) if value is not None else None

    @field_validator("value", mode="before")
    @classmethod
    def numeric_value(cls, value):
        return RecordCreate.numeric_value(value)

    @field_validator("timestamp")
    @classmethod
    def utc_timestamp(cls, value):
        if value is not None:
            return RecordCreate.utc_timestamp(value)
        return value

    @model_validator(mode="after")
    def no_null_values(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide at least one non-null field")
        return self


class RecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    value: float
    category: str
    timestamp: datetime
    owner_id: int
    created_at: datetime
    updated_at: datetime


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    title: str
    value: float
    category: str
    timestamp: datetime
    anomaly: bool


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    timestamp: datetime
    level: str
    action: str
    actor_id: int | None
    detail: str


Item = TypeVar("Item")


class Page(BaseModel, Generic[Item]):
    items: list[Item]
    total: int
    page: int
    page_size: int


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class ImportOut(BaseModel):
    imported: int


class StatsOut(BaseModel):
    count: int
    total: float
    average: float | None
    minimum: float | None
    maximum: float | None


class CategoryStats(StatsOut):
    category: str


class TrendOut(BaseModel):
    timestamp: datetime
    count: int
    total: float
    average: float
    interval: Literal["hour", "day", "month", "year", "decade"] = "hour"
