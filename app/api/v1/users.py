from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import AdminOnly, AnyRole
from app.db.session import SessionDep
from app.models import RoleType, UserRole
from app.schemas.user import UserRoleRead, UserRoleUpsert

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserRoleRead)
async def read_me(session: SessionDep, principal: AnyRole) -> UserRoleRead:
    return UserRoleRead.model_validate(await session.get(UserRole, principal.uid))


@router.get("", response_model=list[UserRoleRead])
async def list_users(
    session: SessionDep,
    principal: AdminOnly,
    role: RoleType | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[UserRoleRead]:
    stmt = select(UserRole).order_by(UserRole.firebase_uid).limit(limit).offset(offset)
    if role is not None:
        stmt = stmt.where(UserRole.role == role)
    return [UserRoleRead.model_validate(user) for user in await session.scalars(stmt)]


@router.put("/{firebase_uid}", response_model=UserRoleRead)
async def upsert_user_role(
    firebase_uid: str, payload: UserRoleUpsert, session: SessionDep, principal: AdminOnly
) -> UserRoleRead:
    """Create or update a user's role. The Firebase UID comes from Firebase Authentication."""
    if firebase_uid == principal.uid and payload.role != RoleType.ADMIN:
        raise HTTPException(status.HTTP_409_CONFLICT, "Admins cannot remove their own admin role")

    user = await session.get(UserRole, firebase_uid)
    if user is None:
        user = UserRole(firebase_uid=firebase_uid)
        session.add(user)
    user.role = payload.role
    user.email = payload.email
    user.full_name = payload.full_name
    try:
        await session.commit()
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email is already used by another user") from exc
    return UserRoleRead.model_validate(user)
