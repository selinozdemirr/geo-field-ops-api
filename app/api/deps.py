"""Who the caller is (a user Principal, or a field Device for incident ingest) and which sites they may reach."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import ColumnElement, Select, exists, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser, bearer_scheme, get_current_user, hash_device_key
from app.db.session import SessionDep
from app.models import DeviceKey, RoleType, UserRole, WorkOrder, Zone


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


@dataclass(frozen=True, slots=True)
class Device:
    """A hardware node authenticated by its device key: it may report only for its own site and node."""

    key_prefix: str
    external_site_id: str
    hardware_node_id: str

    @property
    def uid(self) -> str:
        return f"device:{self.key_prefix}"


async def get_reporter(
    session: SessionDep,
    x_device_key: Annotated[
        str | None, Header(description="Device API key. When present, it is used instead of user authentication.")
    ] = None,
    token: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
    x_dev_user_uid: Annotated[str | None, Header()] = None,
) -> Principal | Device:
    """Incident reporters: a device with an active key, or an operator or admin (manual reports, tests)."""
    if x_device_key is not None:
        key = await session.scalar(
            select(DeviceKey).where(DeviceKey.key_hash == hash_device_key(x_device_key), DeviceKey.is_active)
        )
        if key is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or revoked device key")
        return Device(key.key_prefix, key.external_site_id, key.hardware_node_id)

    principal = await get_principal(await get_current_user(token, x_dev_user_uid), session)
    if principal.role not in (RoleType.OPERATOR, RoleType.ADMIN):
        raise forbidden(f"Requires role: {RoleType.OPERATOR}, {RoleType.ADMIN}, or a device key")
    return principal


AnyRole = Annotated[Principal, Depends(get_principal)]
OperatorOrAdmin = Annotated[Principal, Depends(require_roles(RoleType.OPERATOR, RoleType.ADMIN))]
AdminOnly = Annotated[Principal, Depends(require_roles(RoleType.ADMIN))]
Reporter = Annotated[Principal | Device, Depends(get_reporter)]


def owned_site_ids(uid: str) -> Select[tuple[str]]:
    """An operator's sites: those where they own a zone."""
    return select(Zone.external_site_id).where(Zone.owner_uid == uid)


def work_order_scope(principal: Principal) -> ColumnElement[bool]:
    """Work orders a principal sees in lists and stats: admins all, operators their sites',
    technicians those assigned to them."""
    if principal.role == RoleType.OPERATOR:
        return WorkOrder.external_site_id.in_(owned_site_ids(principal.uid))
    if principal.role == RoleType.TECHNICIAN:
        return WorkOrder.assigned_tech_uid == principal.uid
    return true()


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
