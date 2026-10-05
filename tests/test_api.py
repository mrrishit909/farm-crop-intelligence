"""Integration, end-to-end and security tests against a real Postgres."""
import uuid

import pytest

from core import db, jobs, scenario
from fc import api, world

from .conftest import bearer

AGRO, ANALYST, VIEWER, OTHER = bearer("farm", "agronomist"), bearer("farm", "analyst"), bearer("farm", "viewer"), bearer("other", "agronomist")
ZERO = "00000000-0000-0000-0000-000000000000"


def test_nothing_works_before_a_farm_is_loaded(client):
    assert client.get("/v1/fields", headers=VIEWER).json()["code"] == "no_farm" and client.post("/v1/irrigation-plan", headers=ANALYST, json={}).json()["code"] == "no_farm"
    assert client.post("/v1/scenarios", headers=ANALYST).json()["code"] == "no_farm"


@pytest.fixture(scope="module")
def demo(client):
    results, _ = scenario.run(client, drain=jobs.drain)
    return results


def one(sql, params=(), tenant=None):
    with db.tx(tenant) as c:
        return c.execute(sql, params).fetchone()


def test_demo_journey(demo, seeded):
    load = demo["load"]["result"]
    assert load["images"] == one("SELECT count(*) AS n FROM imagery_assets WHERE day <= 80")["n"] and load["probe_readings"] == one("SELECT count(*) AS n FROM sensor_readings")["n"] - 3 and load["yield_model"]["field_error_pct"] < load["yield_model"]["field_error_baseline_pct"]
    assert [f["crop"] for f in demo["fields"]["items"]] == ["corn", "soybean", "wheat"] and demo["tele"] == {"received": 4, "stored": 3, "duplicates_ignored": 1}
    truth = sorted(int(i) for i in world.build()["fields"][1]["hotspot"].nonzero()[0])
    assert demo["img85"]["hotspots"][0]["zones"] == truth and demo["img90"]["hotspots"][0]["zones"] == truth and demo["img90"]["simulation_truth"]["zones"] == truth
    assert set(demo["img85"]["simple_rule"]["zones"]) - set(truth) or set(truth) - set(demo["img85"]["simple_rule"]["zones"])        # the simple rule gets it wrong somewhere
    h = demo["health"]
    assert h["latest_image_day"] == 90 and h["hotspots"][0]["zones"] == truth and len(h["probes"]) == 3 and all(abs(p["read_mm"] - p["modelled_mm"]) < 15 for p in h["probes"]) and any(r["type"] == "scout" for r in h["recommendations"])
    for k in ("y0", "y1", "y2"):
        y = demo[k]
        assert y["p10_t"] < y["p50_t"] < y["p90_t"] and len(y["zones"]) == world.N and abs(y["p50_t"] / y["baseline_t"] - 1) < 0.15
    p = demo["plan"]
    assert p["plan"]["water_mm"] <= p["water_cap_mm"] and len(p["recommendations"]) == 3 and p["change_pct"]["water_mm"] == pytest.approx(-25, abs=1)
    assert demo["deny"]["code"] == "forbidden" and all(demo[k]["status"] == "accepted" for k in ("ok0", "ok1", "ok2"))
    r = demo["replay"]
    names = [x["name"] for x in r["rows"]]
    assert names[2] == "Accepted water budgets" and r["rows"][2]["water_mm"] <= r["rows"][1]["water_mm"] + 1e-6 and r["rows"][2]["profit"] > r["rows"][1]["profit"] and r["rows"][0]["water_mm"] == 600
    assert len(r["yield_forecast_check"]) == 3 and all(abs(x["error_pct"]) < 12 for x in r["yield_forecast_check"]) and r["hotspot_truth"]["zones"] == truth
    assert demo["audit"]["chain_valid"] and {"farm.loaded", "imagery.registered", "yield.forecast", "irrigation.planned", "recommendation.accepted"} <= {e["action"] for e in demo["audit"]["events"]}


def test_imagery_validation(client, demo, seeded):
    fid = str(api.fid(seeded["farm"], 0))
    post = lambda **kw: client.post("/v1/imagery/register", headers=ANALYST, json={"field_id": fid, "captured_at": "2026-07-27T10:30:00Z", "cloud_pct": 5, "ndvi": [0.8] * world.N, **kw})     # noqa: E731
    assert post(ndvi=[0.8] * 10).status_code == 422 and post(ndvi=[1.5] + [0.8] * (world.N - 1)).json()["code"] == "bad_raster" and post(captured_at="2026-07-27T10:30:00").json()["code"] == "timezone_required"
    assert post(captured_at="2026-09-01T10:30:00Z").json()["code"] == "bad_date" and post(field_id=ZERO).json()["code"] == "field_not_found"
    assert post(captured_at="2026-07-20T10:30:00Z").json()["code"] == "image_exists"             # day 80 was loaded
    cloudy = post(cloud_pct=90).json()
    assert cloudy["usable"] is False and one("SELECT count(*) AS n FROM imagery_assets WHERE cloud_pct > 60")["n"] == 1
    assert post().json()["code"] == "image_exists"                                                       # the cloudy image took day 87
    ok = client.post("/v1/imagery/register", headers=ANALYST, json={"field_id": fid, "captured_at": "2026-07-28T10:30:00Z", "cloud_pct": 5, "ndvi": [0.8] * world.N}).json()
    assert ok["usable"] and ok["hotspots"] == []


def test_telemetry_validation(client, demo, seeded):
    probe = str(uuid.uuid5(seeded["farm"], "probe-0-12"))
    post = lambda **kw: client.post("/v1/telemetry/batch", headers=ANALYST, json={"readings": [{"sensor_id": probe, "ts": "2026-07-30T06:30:00Z", "value": 70, "unit": "mm", **kw}]})     # noqa: E731
    assert post().json()["stored"] == 1 and post().json()["duplicates_ignored"] == 1 and post(sensor_id=ZERO).json()["code"] == "sensor_not_found"
    assert post(ts="2026-07-30T06:30:00").json()["code"] == "timezone_required" and post(value=900).status_code == 422 and post(unit="inches").status_code == 422


def test_recommendation_rules(client, demo):
    rid = demo["plan"]["recommendations"][0]["recommendation_id"]
    assert client.post(f"/v1/recommendations/{rid}/accept", headers=AGRO).json()["code"] == "not_proposed" and client.post(f"/v1/recommendations/{ZERO}/accept", headers=AGRO).status_code == 404
    again = client.post("/v1/irrigation-plan", headers=ANALYST, json={"restriction": 0.5, "futures": 2}).json()
    assert again["plan"]["water_mm"] <= again["water_cap_mm"] and one("SELECT count(*) AS n FROM recommendations WHERE type = 'irrigation' AND status = 'proposed'")["n"] == 3
    new = again["recommendations"][0]["recommendation_id"]
    assert client.post(f"/v1/recommendations/{new}/accept", headers=AGRO).status_code == 200 and one("SELECT status FROM recommendations WHERE id = %s", [rid])["status"] == "superseded"
    assert client.post("/v1/irrigation-plan", headers=ANALYST, json={"restriction": 0.95}).status_code == 422
    assert len(client.get("/v1/recommendations", headers=VIEWER).json()["items"]) >= 7


def test_roles(client, demo, seeded):
    fid = str(api.fid(seeded["farm"], 0))
    assert client.get("/v1/fields").status_code == 401 and client.get("/v1/fields", headers={"Authorization": "Bearer nope"}).status_code == 401
    for path, payload in (("/v1/imagery/register", {}), ("/v1/telemetry/batch", {}), (f"/v1/fields/{fid}/yield-forecast", {}), ("/v1/irrigation-plan", {}), ("/v1/scenarios", {})):
        assert client.post(path, headers=VIEWER, json=payload).status_code == 403, path
    for path in ("/v1/farm:load", f"/v1/recommendations/{ZERO}/accept"):
        assert client.post(path, headers=ANALYST, json={}).status_code == 403, path
    assert client.get("/v1/audit", headers=ANALYST).status_code == 403 and client.get("/v1/audit", headers=AGRO).status_code == 200


def test_another_farm_sees_nothing(client, demo, seeded):
    fid = str(api.fid(seeded["farm"], 1))
    assert client.get("/v1/fields", headers=OTHER).json()["code"] == "no_farm" and client.get(f"/v1/fields/{fid}/health", headers=OTHER).json()["code"] == "no_farm"
    for table in ("farms", "fields", "zones", "sensors", "sensor_readings", "imagery_assets", "detections", "yield_forecasts", "irrigation_plans", "recommendations"):
        assert one(f"SELECT count(*) AS n FROM {table}", tenant=seeded["other"])["n"] == 0 < one(f"SELECT count(*) AS n FROM {table}", tenant=seeded["farm"])["n"], table
    with pytest.raises(Exception, match="row-level security"), db.tx(seeded["other"]) as c:
        c.execute("INSERT INTO farms (id, tenant_id, name, timezone, model_seed, planted_on, now_day) VALUES (%s,%s,'x','UTC',1,'2026-05-01',1)", [uuid.uuid4(), seeded["farm"]])


def test_idempotent_writes(client, demo):
    again = client.post("/v1/irrigation-plan", headers={**ANALYST, "Idempotency-Key": "demo-1:plan"}, json={"restriction": 0.25})
    assert again.status_code == 201 and again.headers["Idempotent-Replay"] == "true" and again.json()["plan_id"] == demo["plan"]["plan_id"]
    assert client.post("/v1/irrigation-plan", headers={**ANALYST, "Idempotency-Key": "demo-1:plan"}, json={"restriction": 0.3}).json()["code"] == "idempotency_key_reused"
    assert client.post("/v1/farm:load", headers=AGRO, json={"seed": 17}).json()["code"] == "farm_exists"
