from datetime import timedelta

import pytest

from app.core import triage
from app.core.config import settings
from app.models import Severity

pytestmark = pytest.mark.anyio


async def test_dashboard_is_served_outside_production(client):
    response = await client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Saha Operasyon Paneli" in response.text
    assert 'integrity="sha256-' in response.text  # CDN assets are pinned


async def test_dashboard_is_disabled_in_production(client, monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    assert (await client.get("/")).status_code == 404


async def test_dashboard_is_not_part_of_the_api_schema(client):
    assert "/" not in (await client.get("/openapi.json")).json()["paths"]


async def test_report_form_posts_valve_state_to_incident_ingest(client):
    html = (await client.get("/")).text
    assert '<input type="checkbox" name="valve_open"' in html
    assert 'api("/incidents/ingest"' in html
    assert "valve_open: form.valve_open.checked" in html  # always a boolean, never omitted


async def test_critical_sla_counter_includes_new_critical_work_orders(client):
    html = (await client.get("/")).text
    # The threshold must cover the whole CRITICAL SLA window, so a just-opened CRITICAL order counts.
    assert "const SLA_WARNING_MS = 4 * 3600 * 1000;" in html
    assert triage.SLA_WINDOW[Severity.CRITICAL] == timedelta(hours=4)
    assert 'order.severity === "CRITICAL" ||' in html


async def test_sla_breach_comes_from_the_server_and_is_shown(client):
    html = (await client.get("/")).text
    assert "order.is_sla_breached" in html  # cards, map and counter use the API's flag
    assert 'id="stat-breached"' in html
    assert "SLA İHLALİ" in html
    assert "return order.is_sla_breached || " in html  # breached orders always count as critical SLA


async def test_assign_list_shows_distances_from_the_recommendation_endpoint(client):
    html = (await client.get("/")).text
    assert "/recommended-technicians`" in html
    assert "${t.firebase_uid} (${formatDistance(t.distance_m)})" in html  # e.g. "tech-1 (340 m)"
    assert "(konum yok)" in html  # technicians without a location stay assignable
    assert '<option value="tech-2">tech-2</option>' in html


async def test_cards_open_the_work_order_history(client):
    html = (await client.get("/")).text
    assert 'data-action="history"' in html
    assert 'id="history" ' in html and 'role="dialog"' in html
    assert "/events`" in html
