"""Role-based access: who the caller is (Principal) and which sites they may reach."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, status
from sqlalchemy import Select, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser
from app.db.session import SessionDep
from app.models import RoleType, UserRole, Zone


@dataclass(frozen=True, slots=True)
class Principal:
    uid: str
    email: str | None
    role: RoleType

    @property
    def is_admin(self) -> bool:
        return self.role == RoleType.ADMIN


def forbidden(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, detail)


async def get_principal(user: CurrentUser, session: SessionDep) -> Principal:
    role = await session.scalar(select(UserRole.role).where(UserRole.firebase_uid == user.uid))
    if role is None:
        raise forbidden("No role assigned to this user")
    return Principal(uid=user.uid, email=user.email, role=role)


def require_roles(*roles: RoleType):
    async def dependency(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if principal.role not in roles:
            raise forbidden(f"Requires role: {', '.join(roles)}")
        return principal

    return dependency


AnyRole = Annotated[Principal, Depends(get_principal)]
OperatorOrAdmin = Annotated[Principal, Depends(require_roles(RoleType.OPERATOR, RoleType.ADMIN))]
AdminOnly = Annotated[Principal, Depends(require_roles(RoleType.ADMIN))]


def owned_site_ids(uid: str) -> Select[tuple[str]]:
    """An operator's sites: those where they own a zone."""
    return select(Zone.external_site_id).where(Zone.owner_uid == uid)


async def ensure_site_access(session: AsyncSession, principal: Principal, external_site_id: str) -> None:
    """Admins reach every site, operators only their own, technicians none (they work per work order)."""
    if principal.is_admin:
        return
    if principal.role == RoleType.OPERATOR:
        owns = await session.scalar(
            select(exists().where(Zone.owner_uid == principal.uid, Zone.external_site_id == external_site_id))
        )
        if owns:
            return
    raise forbidden("No access to this site")
