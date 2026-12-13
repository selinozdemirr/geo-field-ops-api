from pydantic import BaseModel, ConfigDict, Field

from app.models.user import RoleType


class UserRoleUpsert(BaseModel):
    role: RoleType
    email: str | None = Field(default=None, max_length=320)
    full_name: str | None = Field(default=None, max_length=200)


class UserRoleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    firebase_uid: str
    email: str | None
    full_name: str | None
    role: RoleType
