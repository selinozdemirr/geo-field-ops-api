import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class DeviceKeyCreate(BaseModel):
    external_site_id: str = Field(min_length=1, max_length=64)
    hardware_node_id: str = Field(min_length=1, max_length=64)


class DeviceKeyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    external_site_id: str
    hardware_node_id: str
    key_prefix: str
    is_active: bool
    created_at: datetime


class DeviceKeyCreated(DeviceKeyRead):
    # The raw key: returned only in this response, send it as the X-Device-Key header.
    key: str
