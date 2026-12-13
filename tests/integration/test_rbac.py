"""Role-based access: operators are confined to their sites, technicians to their assignments."""

import pytest

from tests.integration.conftest import (
    SQUARE_A,
    SQUARE_B,
    as_user,
    create_work_order,
    create_zone,
    patch_work_order,
)

pytestmark = pytest.mark.anyio


async def test_authenticated_user_without_role_is_forbidden(api):
    for path in ("/api/v1/users/me", "/api/v1/work-orders"):
        response = await api.get(path, headers=as_user("stranger"))
        assert response.status_code == 403


async def test_users_me(api):
    response = await api.get("/api/v1/users/me", headers=as_user("tech-1"))
    assert response.json()["role"] == "technician"


async def test_only_admins_manage_roles(api):
    body = {"role": "technician", "email": "new@example.com", "full_name": "New Tech"}
    assert (await api.put("/api/v1/users/new-tech", json=body, headers=as_user("op-1"))).status_code == 403
    assert (await api.get("/api/v1/users", headers=as_user("tech-1"))).status_code == 403

    created = await api.put("/api/v1/users/new-tech", json=body, headers=as_user("admin-1"))
    assert created.status_code == 200
    assert created.json()["role"] == "technician"
    promoted = await api.put("/api/v1/users/new-tech", json={**body, "role": "operator"}, headers=as_user("admin-1"))
    assert promoted.json()["role"] == "operator"

    technicians = await api.get("/api/v1/users", params={"role": "technician"}, headers=as_user("admin-1"))
    assert {user["firebase_uid"] for user in technicians.json()} == {"tech-1", "tech-2"}

    demote_self = await api.put("/api/v1/users/admin-1", json={"role": "operator"}, headers=as_user("admin-1"))
    assert demote_self.status_code == 409
    duplicate_email = await api.put(
        "/api/v1/users/other", json={"role": "operator", "email": "op-1@example.com"}, headers=as_user("admin-1")
    )
    assert duplicate_email.status_code == 409


async def test_operator_is_confined_to_own_sites(api):
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    zone_b = await create_zone(api, "op-2", "SITE-B", SQUARE_B)
    wo_a = await create_work_order(api, "op-1", "SITE-A", 29.0, 41.0)
    wo_b = await create_work_order(api, "op-2", "SITE-B", 32.85, 39.93)
    op1 = as_user("op-1")

    # Zones: another operator's site can be neither claimed nor read.
    claim = await api.post(
        "/api/v1/zones",
        json={"external_site_id": "SITE-B", "name": "x", "geometry": {"type": "Polygon", "coordinates": [SQUARE_B]}},
        headers=op1,
    )
    assert claim.status_code == 403
    assert [z["external_site_id"] for z in (await api.get("/api/v1/zones", headers=op1)).json()] == ["SITE-A"]
    assert (await api.get(f"/api/v1/zones/{zone_b['id']}", headers=op1)).status_code == 403

    # Work orders.
    assert [wo["id"] for wo in (await api.get("/api/v1/work-orders", headers=op1)).json()] == [wo_a["id"]]
    assert (await api.get(f"/api/v1/work-orders/{wo_b['id']}", headers=op1)).status_code == 403
    assert (await patch_work_order(api, "op-1", wo_b["id"], status="ASSIGNED")).status_code == 403
    for site in ("SITE-B", "SITE-WITHOUT-ZONES"):
        response = await api.post(
            "/api/v1/work-orders",
            json={"external_site_id": site, "incident_type": "VALVE_STUCK", "severity": "HIGH",
                  "location": {"type": "Point", "coordinates": [32.85, 39.93]}},
            headers=op1,
        )
        assert response.status_code == 403

    # Telemetry.
    log = {"external_site_id": "SITE-B", "hardware_node_id": "N9", "event_type": "reading",
           "recorded_at": "2026-01-01T00:00:00Z"}
    assert (await api.post("/api/v1/logs", json=[log], headers=op1)).status_code == 403
    assert (await api.post("/api/v1/logs", json=[log], headers=as_user("op-2"))).status_code == 201
    assert (await api.get("/api/v1/logs", params={"external_site_id": "SITE-B"}, headers=op1)).json() == []

    # Admins see every site.
    admin = as_user("admin-1")
    assert len((await api.get("/api/v1/zones", headers=admin)).json()) == 2
    assert len((await api.get("/api/v1/work-orders", headers=admin)).json()) == 2
    assert len((await api.get("/api/v1/logs", headers=admin)).json()) == 1


async def test_admin_creates_zones_for_operators(api):
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    # Without owner_uid an admin's zone goes to the site's existing owner.
    assert (await create_zone(api, "admin-1", "SITE-A", SQUARE_A))["owner_uid"] == "op-1"
    assert (await create_zone(api, "admin-1", "SITE-B", SQUARE_B, owner_uid="op-2"))["owner_uid"] == "op-2"

    def zone(site, owner):
        return {"external_site_id": site, "name": "x", "owner_uid": owner,
                "geometry": {"type": "Polygon", "coordinates": [SQUARE_A]}}

    admin = as_user("admin-1")
    assert (await api.post("/api/v1/zones", json=zone("SITE-A", "op-2"), headers=admin)).status_code == 409
    assert (await api.post("/api/v1/zones", json=zone("SITE-C", "tech-1"), headers=admin)).status_code == 422
    assert (await api.post("/api/v1/zones", json=zone("SITE-C", "op-2"), headers=as_user("op-1"))).status_code == 403


async def test_status_transitions_by_role(api):
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    wo_id = (await create_work_order(api, "op-1", "SITE-A", 29.0, 41.0))["id"]

    assert (await patch_work_order(api, "op-1", wo_id, assigned_tech_uid="tech-1")).status_code == 403
    assert (await patch_work_order(api, "admin-1", wo_id, assigned_tech_uid="op-1")).status_code == 422
    assert (await patch_work_order(api, "admin-1", wo_id, assigned_tech_uid="tech-1")).json()["status"] == "ASSIGNED"

    assert (await patch_work_order(api, "op-1", wo_id, status="IN_PROGRESS")).status_code == 403
    assert (await patch_work_order(api, "tech-2", wo_id, status="IN_PROGRESS")).status_code == 403
    assert (await patch_work_order(api, "tech-1", wo_id, status="IN_PROGRESS")).status_code == 200
    assert (await patch_work_order(api, "tech-1", wo_id, assigned_tech_uid="tech-2")).status_code == 403
    assert (await patch_work_order(api, "tech-1", wo_id, status="RESOLVED")).status_code == 200
    assert (await patch_work_order(api, "tech-1", wo_id, status="VERIFIED")).status_code == 403
    assert (await patch_work_order(api, "tech-1", wo_id, status="IN_PROGRESS")).status_code == 403  # reopen
    assert (await patch_work_order(api, "op-1", wo_id, status="VERIFIED")).json()["status"] == "VERIFIED"
    # Invalid in the lifecycle for everyone: 409, not 403.
    assert (await patch_work_order(api, "admin-1", wo_id, status="IN_PROGRESS")).status_code == 409


async def test_technician_sees_assigned_and_nearby_open_work_orders(api):
    await create_zone(api, "op-1", "SITE-A", SQUARE_A)
    mine = await create_work_order(api, "op-1", "SITE-A", 29.0, 41.0)
    open_near = await create_work_order(api, "op-1", "SITE-A", 29.001, 41.001)
    others = await create_work_order(api, "op-1", "SITE-A", 29.002, 41.002)
    open_far = await create_work_order(api, "op-1", "SITE-A", 29.3, 41.3)
    await patch_work_order(api, "admin-1", mine["id"], assigned_tech_uid="tech-1")
    await patch_work_order(api, "admin-1", others["id"], assigned_tech_uid="tech-2")
    tech = as_user("tech-1")

    listed = (await api.get("/api/v1/work-orders", headers=tech)).json()
    assert [wo["id"] for wo in listed] == [mine["id"]]

    nearby = await api.get(
        "/api/v1/work-orders", params={"near_lon": 29.0, "near_lat": 41.0, "radius_m": 2000}, headers=tech
    )
    assert {wo["id"] for wo in nearby.json()} == {mine["id"], open_near["id"]}
    assert open_far["id"] not in {wo["id"] for wo in nearby.json()}

    assert (await api.get(f"/api/v1/work-orders/{open_near['id']}", headers=tech)).status_code == 200
    assert (await api.get(f"/api/v1/work-orders/{others['id']}", headers=tech)).status_code == 403
    assert (await patch_work_order(api, "tech-1", open_near["id"], status="ASSIGNED")).status_code == 403

    # Technicians do not manage sites, telemetry or work order intake.
    assert (await api.get("/api/v1/zones", headers=tech)).status_code == 403
    assert (await api.get("/api/v1/logs", headers=tech)).status_code == 403
    response = await api.post(
        "/api/v1/work-orders",
        json={"external_site_id": "SITE-A", "incident_type": "VALVE_STUCK", "severity": "HIGH",
              "location": {"type": "Point", "coordinates": [29.0, 41.0]}},
        headers=tech,
    )
    assert response.status_code == 403
