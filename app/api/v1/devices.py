import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.api.deps import OperatorOrAdmin, ensure_site_access, owned_site_ids
from app.core.security import generate_device_key
from app.db.session import SessionDep
from app.models import DeviceKey
from app.schemas.device import DeviceKeyCreate, DeviceKeyCreated, DeviceKeyRead

router = APIRouter(prefix="/devices", tags=["devices"])


@router.post("/keys", response_model=DeviceKeyCreated, status_code=status.HTTP_201_CREATED)
async def create_device_key(
    payload: DeviceKeyCreate, session: SessionDep, principal: OperatorOrAdmin
) -> DeviceKeyCreated:
    """Issue an API key for one hardware node. The raw key is returned only in this response."""
    await ensure_site_access(session, principal, payload.external_site_id)
    raw_key, prefix, key_hash = generate_device_key()
    key = DeviceKey(**payload.model_dump(), key_prefix=prefix, key_hash=key_hash)
    session.add(key)
    await session.commit()
    await session.refresh(key)
    return DeviceKeyCreated(**DeviceKeyRead.model_validate(key).model_dump(), key=raw_key)


@router.get("/keys", response_model=list[DeviceKeyRead])
async def list_device_keys(
    session: SessionDep,
    principal: OperatorOrAdmin,
    external_site_id: str | None = None,
    hardware_node_id: str | None = None,
) -> list[DeviceKeyRead]:
    stmt = select(DeviceKey).order_by(DeviceKey.created_at.desc(), DeviceKey.id)
    if not principal.is_admin:
        stmt = stmt.where(DeviceKey.external_site_id.in_(owned_site_ids(principal.uid)))
    if external_site_id is not None:
        stmt = stmt.where(DeviceKey.external_site_id == external_site_id)
    if hardware_node_id is not None:
        stmt = stmt.where(DeviceKey.hardware_node_id == hardware_node_id)
    return [DeviceKeyRead.model_validate(key) for key in await session.scalars(stmt)]


@router.delete("/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_device_key(key_id: uuid.UUID, session: SessionDep, principal: OperatorOrAdmin) -> None:
    """Deactivate a key: requests with it are rejected from now on. The record is kept for traceability."""
    key = await session.get(DeviceKey, key_id)
    if key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device key not found")
    await ensure_site_access(session, principal, key.external_site_id)
    key.is_active = False
    await session.commit()
