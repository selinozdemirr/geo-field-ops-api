"""Device keys: issued per site and hardware node, stored only as a hash, scoped on incident ingest."""

import hashlib

import pytest
from sqlalchemy import select

from app.models import DeviceKey
from tests.integration.conftest import SQUARE_A, as_user, create_zone
from tests.integration.test_incident_ingest import log_count, reading

pytestmark = pytest.mark.anyio


async def issue_key(api, uid="op-1", site="SITE-A", node="N-1"):
    return await api.post(
        "/api/v1/devices/keys", json={"external_site_id": site, "hardware_node_id": node}, headers=as_user(uid)
    )


async def device_ingest(api, key: str, **overrides):
    return await api.post("/api/v1/incidents/ingest", json=reading(**overrides), headers={"X-Device-Key": key})


@pytest.fixture
async def zone(api):
    return await create_zone(api, "op-1", "SITE-A", SQUARE_A)


@pytest.fixture
async def device(api, zone) -> dict:
    response = await issue_key(api)
    assert response.status_code == 201, response.text
    return response.json()


async def test_raw_key_is_returned_once_and_only_its_hash_is_stored(api, db_sessions, device):
    assert device["key_prefix"].startswith("dk_")
    assert device["key"].startswith(device["key_prefix"] + "_")
    assert device["is_active"] is True

    async with db_sessions() as session:
        row = await session.scalar(select(DeviceKey).where(DeviceKey.id == device["id"]))
    assert row.key_hash == hashlib.sha256(device["key"].encode()).hexdigest()
    assert device["key"] not in {row.key_prefix, row.key_hash}

    [listed] = (await api.get("/api/v1/devices/keys", headers=as_user("op-1"))).json()
    assert listed["id"] == device["id"]
    assert "key" not in listed and "key_hash" not in listed


async def test_keys_are_issued_only_for_own_sites(api, zone):
    assert (await issue_key(api, uid="op-2")).status_code == 403  # SITE-A belongs to op-1
    assert (await issue_key(api, uid="tech-1")).status_code == 403
    assert (await issue_key(api, uid="admin-1", site="SITE-B")).status_code == 201

    assert (await api.get("/api/v1/devices/keys", headers=as_user("op-2"))).json() == []
    assert len((await api.get("/api/v1/devices/keys", headers=as_user("admin-1"))).json()) == 1


async def test_device_reports_incident_for_its_own_node(api, device):
    first = await device_ingest(api, device["key"])
    assert first.status_code == 201
    work_order = first.json()["work_order"]
    assert work_order["reported_by_uid"] == f"device:{device['key_prefix']}"
    assert work_order["severity"] == "CRITICAL"

    again = await device_ingest(api, device["key"])
    assert again.status_code == 200
    assert again.json()["created"] is False
    assert again.json()["work_order"]["id"] == work_order["id"]

    [created] = (await api.get(f"/api/v1/work-orders/{work_order['id']}/events", headers=as_user("op-1"))).json()
    assert created["event_type"] == "CREATED"
    assert created["actor_uid"] == f"device:{device['key_prefix']}"


async def test_device_key_is_scoped_to_its_site_and_node(api, device):
    assert (await device_ingest(api, device["key"], hardware_node_id="N-2")).status_code == 403
    assert (await device_ingest(api, device["key"], external_site_id="SITE-B")).status_code == 403
    assert await log_count(api, "N-1") == 0
    assert await log_count(api, "N-2") == 0


async def test_unknown_and_revoked_keys_are_rejected(api, device):
    assert (await device_ingest(api, "dk_00000000_not-a-real-key")).status_code == 401
    assert (await device_ingest(api, device["key"] + "x")).status_code == 401

    url = f"/api/v1/devices/keys/{device['id']}"
    assert (await api.delete(url, headers=as_user("op-2"))).status_code == 403
    assert (await api.delete(url, headers=as_user("op-1"))).status_code == 204
    assert (await device_ingest(api, device["key"])).status_code == 401

    [listed] = (await api.get("/api/v1/devices/keys", headers=as_user("op-1"))).json()
    assert listed["is_active"] is False
    unknown = "/api/v1/devices/keys/00000000-0000-0000-0000-000000000000"
    assert (await api.delete(unknown, headers=as_user("admin-1"))).status_code == 404


async def test_users_still_report_but_technicians_need_a_device_key(api, zone):
    response = await api.post("/api/v1/incidents/ingest", json=reading(), headers=as_user("op-1"))
    assert response.status_code == 201
    assert response.json()["work_order"]["reported_by_uid"] == "op-1"

    assert (await api.post("/api/v1/incidents/ingest", json=reading(), headers=as_user("tech-1"))).status_code == 403
    assert (await api.post("/api/v1/incidents/ingest", json=reading())).status_code == 401
