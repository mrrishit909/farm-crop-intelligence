"""Public API (modular monolith). Blueprint services map to: field-service, sensor-gateway (telemetry), imagery-ingestion
(register an NDVI raster), vision-service (stress hotspots), yield-service, irrigation-optimizer, recommendation-service
(proposals an agronomist accepts). Not built: map tiles, drone or satellite adapters, a pipeline orchestrator.

    uvicorn fc.api:app          python -m core.jobs fc.api      # the worker
"""
import datetime
import uuid

import numpy as np
from fastapi import Depends, Header
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from core import audit, db, jobs
from core.app import Ctx, Problem, create_app, run

from . import engine, world

READ = {"farm:read", "jobs:read"}
ANALYSE = READ | {"imagery:write", "telemetry:write", "forecast:run", "plan:run", "scenarios:run"}
PERMISSIONS = {"viewer": READ, "analyst": ANALYSE, "agronomist": ANALYSE | {"farm:load", "recommendations:accept", "audit:read"}}
app = create_app("farm-crop-intelligence", PERMISSIONS)
auth = app.state.auth
IdemKey = Header(None, alias="Idempotency-Key")
PLANTED = datetime.date(2026, 5, 1)
SEASON_SEED = 1
LOADED_THROUGH = 80           # images in the loaded history run to this day; the demo registers the later ones


def on_day(day):
    return datetime.datetime.combine(PLANTED + datetime.timedelta(days=int(day)), datetime.time(10, 30), tzinfo=datetime.UTC)


def fid(t, k):
    return uuid.uuid5(t, f"field-{k}")


def worker_ctx(job):
    return Ctx(job["tenant_id"], uuid.UUID(job["payload"]["actor_id"]), "worker", "system")


def state(c):
    """Everything the models need, from storage: the farm, each field's images, the weather record and the water applied."""
    farm = c.execute("SELECT * FROM farms").fetchone()
    if not farm:
        raise Problem(409, "no_farm", "load a farm first: POST /v1/farm:load")
    w, now = world.build(farm["model_seed"]), farm["now_day"]
    wx = c.execute("SELECT day, et0_mm, rain_mm FROM weather_days ORDER BY day").fetchall()
    et0, rain = np.array([r["et0_mm"] for r in wx]), np.array([r["rain_mm"] for r in wx])
    fields = c.execute("SELECT id, ordinal, name FROM fields ORDER BY ordinal").fetchall()
    st = {"farm": farm, "w": w, "now": now, "et0": et0, "rain": rain, "fields": fields, "imgs": {}, "irr": {}, "model": engine.model(farm["model_seed"])}
    for f in fields:
        st["imgs"][f["ordinal"]] = {r["day"]: np.array(r["ndvi"]) for r in c.execute("SELECT day, ndvi FROM imagery_assets WHERE field_id = %s AND cloud_pct <= 60 ORDER BY day", [f["id"]])}
        irr = np.zeros(now)
        for r in c.execute("SELECT day, mm FROM irrigation_log WHERE field_id = %s", [f["id"]]):
            irr[r["day"]] = r["mm"]
        st["irr"][f["ordinal"]] = irr
    return st


def balance(st, k):
    """The field's soil-water balance so far, from the weather record and the water applied."""
    f = st["w"]["fields"][k]
    return world.grow(f, st["et0"][:st["now"]], st["rain"][:st["now"]], st["irr"][k][:st["now"]], hotspot=np.zeros(world.N, bool))


def field_row(c, field_id):
    f = c.execute("SELECT f.*, cc.crop FROM fields f JOIN crop_cycles cc ON cc.field_id = f.id WHERE f.id = %s", [field_id]).fetchone()
    if not f:
        raise Problem(404, "field_not_found")
    return f


def redetect(c, ctx, st, f):
    """Run hotspot detection on everything known about a field; keep the detections current and propose scouting once."""
    imgs = st["imgs"][f["ordinal"]]
    clusters, z = engine.detect(imgs)
    c.execute("DELETE FROM detections WHERE field_id = %s", [f["id"]])
    if clusters:
        latest = c.execute("SELECT id, day FROM imagery_assets WHERE field_id = %s AND cloud_pct <= 60 ORDER BY day DESC LIMIT 1", [f["id"]]).fetchone()
        for cl in clusters:
            c.execute("INSERT INTO detections (id, tenant_id, imagery_id, field_id, class, score, zones, onset_day, detail, model_version) VALUES (%s,%s,%s,%s,'stress_hotspot',%s,%s,%s,%s,%s)",
                      [uuid.uuid7(), ctx.tenant_id, latest["id"], f["id"], cl["score"], cl["zones"], cl["onset_day"], Jsonb(cl), engine.VERSION])
            open_ = c.execute("SELECT 1 FROM recommendations WHERE field_id = %s AND type = 'scout' AND status <> 'superseded' AND action->'zones' ?| %s", [f["id"], [str(z_) for z_ in cl["zones"]]]).fetchone()
            if not open_:
                c.execute("INSERT INTO recommendations (id, tenant_id, field_id, type, valid_from, valid_to, action, expected_gain, evidence) VALUES (%s,%s,%s,'scout',%s,%s,%s,%s,%s)",
                          [uuid.uuid7(), ctx.tenant_id, f["id"], on_day(latest["day"]), on_day(latest["day"] + 7), Jsonb({"what": "walk the patch, sample leaves and soil", "zones": [str(z_) for z_ in cl["zones"]], "hectares": len(cl["zones"])}),
                           Jsonb({"if_disease_and_treated": "limits the loss to the patch", "yield_at_stake_t": round(len(cl["zones"]) * world.CROPS[f["crop"]]["y_pot"] * world.HOTSPOT["yield_loss"], 1)}),
                           Jsonb({"onset_day": cl["onset_day"], "mean_z": cl["mean_z"], "ndvi_drop": cl["ndvi_drop"], "images_used": len(imgs), "how": "NDVI against the field median that day and the zone's own normal from early images; flagged below -3 noise units on two consecutive images"})])
    return clusters, z


# ---------------------------------------------------------------- field-service

class LoadIn(BaseModel):
    seed: int = Field(17, ge=0, le=10 ** 6)


@app.post("/v1/farm:load", status_code=202, tags=["farm"], summary="(+) Load a synthetic farm at day 90 of the season: fields, zones, probes, weather, water applied, images to day 80")
def load_farm(body: LoadIn, ctx: Ctx = Depends(auth("farm:load")), idem: str | None = IdemKey):
    def work(c):
        if c.execute("SELECT 1 FROM farms LIMIT 1").fetchone():
            raise Problem(409, "farm_exists", "this tenant already has a farm")
        return 202, jobs.enqueue(c, ctx, "farm.load", body.model_dump())
    return run(ctx, idem, body, work)


@jobs.handler("farm.load")
def load_job(c, job):
    t, w, now = job["tenant_id"], world.build(job["payload"]["seed"]), world.NOW
    truth = world.season(w, SEASON_SEED)
    farm_id = uuid.uuid5(t, "farm")
    c.execute("INSERT INTO farms (id, tenant_id, name, timezone, model_seed, planted_on, now_day) VALUES (%s,%s,'Riverbend Farms','UTC',%s,%s,%s)", [farm_id, t, w["seed"], PLANTED, now])
    db.load(c, "weather_days", ["tenant_id", "farm_id", "day", "et0_mm", "rain_mm"], [(t, farm_id, d, round(float(truth["et0"][d]), 2), float(truth["rain"][d])) for d in range(now)])
    fixed = world.fixed_schedule()
    n_img = 0
    for f, g in zip(w["fields"], truth["fields"]):
        k, fi = f["index"], fid(t, f["index"])
        c.execute("INSERT INTO fields (id, tenant_id, farm_id, ordinal, name, area_ha, nx, ny) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [fi, t, farm_id, k, f["name"], f["area_ha"], world.NX, world.NY])
        c.execute("INSERT INTO crop_cycles (id, tenant_id, field_id, crop, variety, planted_on, expected_harvest) VALUES (%s,%s,%s,%s,'standard',%s,%s)", [uuid.uuid7(), t, fi, f["crop"], PLANTED, PLANTED + datetime.timedelta(days=world.DAYS)])
        db.load(c, "zones", ["id", "tenant_id", "field_id", "ordinal", "x", "y", "soil_capacity_mm"], [(uuid.uuid5(t, f"zone-{k}-{i}"), t, fi, i, int(f["x"][i]), int(f["y"][i]), round(float(f["cap"][i]), 1)) for i in range(world.N)])
        db.load(c, "irrigation_log", ["tenant_id", "field_id", "day", "mm"], [(t, fi, d, float(fixed[d])) for d in range(now) if fixed[d]])
        probes = [(uuid.uuid5(t, f"probe-{k}-{z}"), z) for z in world.PROBES]
        db.load(c, "sensors", ["id", "tenant_id", "field_id", "sensor_type", "zone_ordinal"], [(pid, t, fi, "soil_moisture", z) for pid, z in probes])
        r = np.random.default_rng([w["seed"], k])
        db.load(c, "sensor_readings", ["sensor_id", "ts", "value", "unit", "tenant_id"], [(pid, on_day(d) - datetime.timedelta(hours=4), round(float(g["sw"][d][z] + r.normal(0, 3)), 1), "mm", t) for pid, z in probes for d in range(now)])
        imgs = world.images(g["ndvi"], 5 + k)
        rows = [(uuid.uuid5(t, f"img-{k}-{d}"), t, fi, "sentinel-2", on_day(d), f"s3://imagery/{f['name'].lower().replace(' ', '-')}/{d:03d}.tif", round(float(np.random.default_rng([w['seed'], k, d]).uniform(0, 25)), 1), d, [round(float(v), 4) for v in imgs[d]]) for d in sorted(imgs) if d <= LOADED_THROUGH]
        db.load(c, "imagery_assets", ["id", "tenant_id", "field_id", "source", "captured_at", "uri", "cloud_pct", "day", "ndvi"], rows)
        n_img += len(rows)
    metrics = engine.model(w["seed"])["metrics"]
    c.execute("INSERT INTO yield_models (id, tenant_id, version, metrics) VALUES (%s,%s,%s,%s)", [uuid.uuid7(), t, engine.VERSION, Jsonb(metrics)])
    st, ctx = state(c), worker_ctx(job)
    found = {f["name"]: len(redetect(c, ctx, st, c.execute("SELECT f.*, cc.crop FROM fields f JOIN crop_cycles cc ON cc.field_id = f.id WHERE f.id = %s", [f["id"]]).fetchone())[0]) for f in st["fields"]}
    out = {"farm_id": farm_id, "day": now, "date": str(PLANTED + datetime.timedelta(days=now)), "fields": [{"field_id": fid(t, f["index"]), "name": f["name"], "crop": f["crop"], "hectares": f["area_ha"]} for f in w["fields"]], "hectares": world.N * len(w["fields"]),
           "weather_days": now, "images": n_img, "probe_readings": now * len(world.PROBES) * len(w["fields"]), "water_applied_mm": float(fixed[:now].sum()), "hotspots_found_in_loaded_images": found, "yield_model": metrics}
    audit.record(c, ctx, "farm.loaded", "farm", farm_id, {"fields": len(w["fields"]), "images": n_img, "day": now})
    return out


@app.get("/v1/fields", tags=["farm"], summary="(+) The fields, their crops and the latest image day")
def fields(ctx: Ctx = Depends(auth("farm:read"))):
    with db.tx(ctx.tenant_id) as c:
        state(c)
        rows = c.execute("""SELECT f.id AS field_id, f.ordinal, f.name, cc.crop, f.area_ha, (SELECT max(day) FROM imagery_assets i WHERE i.field_id = f.id) AS latest_image_day,
                                   (SELECT count(*) FROM detections d WHERE d.field_id = f.id) AS hotspots FROM fields f JOIN crop_cycles cc ON cc.field_id = f.id ORDER BY f.ordinal""").fetchall()
    return jsonable_encoder({"items": rows})


# ---------------------------------------------------------------- sensor-gateway and imagery-ingestion

class Reading(BaseModel):
    sensor_id: uuid.UUID
    ts: datetime.datetime
    value: float = Field(ge=0, le=300, description="Soil water in the root zone, mm")
    unit: str = Field("mm", pattern="^mm$")


class TelemetryIn(BaseModel):
    readings: list[Reading] = Field(min_length=1, max_length=5000)


@app.post("/v1/telemetry/batch", status_code=200, tags=["telemetry"], summary="Soil-probe readings. A reading already stored for that probe and time is ignored")
def telemetry(body: TelemetryIn, ctx: Ctx = Depends(auth("telemetry:write")), idem: str | None = IdemKey):
    def work(c):
        ids = {r.sensor_id for r in body.readings}
        known = {r["id"] for r in c.execute("SELECT id FROM sensors WHERE id = ANY(%s)", [list(ids)])}
        if ids - known:
            raise Problem(404, "sensor_not_found", str(sorted(ids - known)[0]))
        if any(r.ts.tzinfo is None for r in body.readings):
            raise Problem(422, "timezone_required", "timestamps must carry a UTC offset")
        stored = sum(bool(c.execute("INSERT INTO sensor_readings (sensor_id, ts, value, unit, tenant_id) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING ts", [r.sensor_id, r.ts, r.value, r.unit, ctx.tenant_id]).fetchone()) for r in body.readings)
        return 200, {"received": len(body.readings), "stored": stored, "duplicates_ignored": len(body.readings) - stored}
    return run(ctx, idem, body, work)


class ImageIn(BaseModel):
    field_id: uuid.UUID
    captured_at: datetime.datetime
    source: str = Field("sentinel-2", max_length=40)
    cloud_pct: float = Field(ge=0, le=100)
    ndvi: list[float] = Field(min_length=world.N, max_length=world.N, description=f"NDVI per zone, {world.NX} x {world.NY} row by row")


@app.post("/v1/imagery/register", status_code=201, tags=["imagery"], summary="Register an NDVI raster for a field and run hotspot detection on everything known. Over 60% cloud is stored but not used")
def register(body: ImageIn, ctx: Ctx = Depends(auth("imagery:write")), idem: str | None = IdemKey):
    def work(c):
        if body.captured_at.tzinfo is None:
            raise Problem(422, "timezone_required")
        if not all(0 <= v <= 1 for v in body.ndvi):
            raise Problem(422, "bad_raster", "NDVI values must lie between 0 and 1")
        st, f = state(c), field_row(c, body.field_id)
        day = (body.captured_at.date() - PLANTED).days
        if not 0 < day <= st["now"]:
            raise Problem(422, "bad_date", f"the image must be from the season so far (day 1 to {st['now']})")
        if c.execute("SELECT 1 FROM imagery_assets WHERE field_id = %s AND day = %s", [f["id"], day]).fetchone():
            raise Problem(409, "image_exists", f"an image for day {day} is already registered")
        iid = uuid.uuid7()
        c.execute("INSERT INTO imagery_assets (id, tenant_id, field_id, source, captured_at, uri, cloud_pct, day, ndvi) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", [iid, ctx.tenant_id, f["id"], body.source, body.captured_at, f"upload://{iid}", body.cloud_pct, day, body.ndvi])
        if body.cloud_pct > 60:
            return 201, {"imagery_id": iid, "day": day, "usable": False, "reason": "too cloudy; stored for the record, not used"}
        st = state(c)
        clusters, _ = redetect(c, ctx, st, f)
        hot = st["w"]["fields"][f["ordinal"]].get("hotspot")
        audit.record(c, ctx, "imagery.registered", "imagery", iid, {"field": f["name"], "day": day, "hotspots": len(clusters)})
        return 201, {"imagery_id": iid, "day": day, "usable": True, "images_for_field": len(st["imgs"][f["ordinal"]]), "hotspots": clusters, "simple_rule": {"rule": f"NDVI below {engine.SIMPLE_NDVI}", "zones": engine.simple_flags(np.array(body.ndvi))},
                     "simulation_truth": {"zones": [int(i) for i in np.flatnonzero(hot)] if hot is not None else [], "onset_day": world.HOTSPOT["onset"] if hot is not None else None}}
    return run(ctx, idem, body, work)


@app.get("/v1/fields/{field_id}/health", tags=["fields"], summary="One field now: latest NDVI, hotspot detections, soil water by zone against the probes, stress so far, open recommendations")
def health(field_id: uuid.UUID, ctx: Ctx = Depends(auth("farm:read"))):
    with db.tx(ctx.tenant_id) as c:
        st, f = state(c), field_row(c, field_id)
        k = f["ordinal"]
        dets = c.execute("SELECT id, score, zones, onset_day, detail FROM detections WHERE field_id = %s ORDER BY onset_day", [f["id"]]).fetchall()
        recs = c.execute("SELECT id, type, status, action, expected_gain, evidence, valid_to FROM recommendations WHERE field_id = %s ORDER BY created_at", [f["id"]]).fetchall()
        probes = c.execute("""SELECT s.zone_ordinal, r.value, r.ts FROM sensors s JOIN LATERAL (SELECT value, ts FROM sensor_readings r WHERE r.sensor_id = s.id ORDER BY ts DESC LIMIT 1) r ON true WHERE s.field_id = %s ORDER BY s.zone_ordinal""", [f["id"]]).fetchall()
    w, imgs = st["w"], st["imgs"][k]
    g, fld = balance(st, k), w["fields"][k]
    _, z = engine.detect(imgs)
    latest = max(imgs)
    wgt = world.sensitivity(np.arange(st["now"]))
    return jsonable_encoder({"field_id": field_id, "name": f["name"], "crop": f["crop"], "day": st["now"], "grid": [world.NX, world.NY], "latest_image_day": latest, "images": len(imgs), "ndvi": [round(float(v), 3) for v in imgs[latest]],
                             "z": [round(float(v), 2) for v in z] if z is not None else None, "hotspots": dets, "simple_rule_zones": engine.simple_flags(imgs[latest]),
                             "soil_water_mm": [round(float(v), 1) for v in g["sw"][-1]], "soil_capacity_mm": [round(float(v), 1) for v in fld["cap"]], "soil_water_share": round(float((g["sw"][-1] / fld["cap"]).mean()), 3),
                             "probes": [{"zone": p["zone_ordinal"], "read_mm": p["value"], "modelled_mm": round(float(g["sw"][-1][p["zone_ordinal"]]), 1), "at": p["ts"]} for p in probes],
                             "stress_index_so_far": round(float((g["stress"] * wgt[:, None]).sum() / wgt.sum() / world.N), 4), "stress_by_zone": [round(float(v), 3) for v in (g["stress"] * wgt[:, None]).sum(axis=0) / wgt.sum()],
                             "water_applied_mm": float(st["irr"][k].sum()), "rain_mm": float(st["rain"][:st["now"]].sum()), "recommendations": recs})


# ---------------------------------------------------------------- yield-service

@app.post("/v1/fields/{field_id}/yield-forecast", status_code=201, tags=["fields"], summary="Forecast the field's yield from the images and water balance so far, with a 10–90% band, beside the crop's historical average")
def yield_forecast(field_id: uuid.UUID, ctx: Ctx = Depends(auth("forecast:run")), idem: str | None = IdemKey):
    def work(c):
        st, f = state(c), field_row(c, field_id)
        k, m = f["ordinal"], st["model"]
        p50, p10, p90 = engine.forecast(m, st["w"]["fields"][k], st["imgs"][k], st["et0"], st["rain"], st["irr"][k], st["now"])
        base = m["baseline"][f["crop"]] * world.N
        yid = uuid.uuid7()
        zones = [{"zone": i, "p10": round(float(p10[i]), 2), "p50": round(float(p50[i]), 2), "p90": round(float(p90[i]), 2)} for i in range(world.N)]
        c.execute("INSERT INTO yield_forecasts (id, tenant_id, field_id, day, p10_t, p50_t, p90_t, baseline_t, per_zone, model_version) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                  [yid, ctx.tenant_id, f["id"], st["now"], float(p10.sum()), float(p50.sum()), float(p90.sum()), base, Jsonb(zones), engine.VERSION])
        audit.record(c, ctx, "yield.forecast", "field", f["id"], {"field": f["name"], "p50_t": round(float(p50.sum()), 1)})
        return 201, {"forecast_id": yid, "field_id": f["id"], "name": f["name"], "crop": f["crop"], "day": st["now"], "hectares": world.N, "p10_t": round(float(p10.sum()), 1), "p50_t": round(float(p50.sum()), 1), "p90_t": round(float(p90.sum()), 1),
                     "baseline_t": round(base, 1), "baseline": "the crop's average yield over the 24 training seasons", "t_per_ha": round(float(p50.mean()), 2), "zones": zones, "model": engine.VERSION, **{k_: v for k_, v in m["metrics"].items() if k_ in ("field_error_pct", "field_error_baseline_pct", "inside_10_90_band")},
                     "band_note": "the field band adds the zone quantiles, which is wider than the true field band when zones err independently"}
    return run(ctx, idem, {}, work)


# ---------------------------------------------------------------- irrigation-optimizer and recommendation-service

class PlanIn(BaseModel):
    restriction: float = Field(0.25, ge=0, le=0.8, description="Share of the fixed schedule's remaining water that is no longer available")
    futures: int = Field(6, ge=2, le=12)


@app.post("/v1/irrigation-plan", status_code=201, tags=["irrigation"], summary="(+) A water budget per field for the rest of the season under a restriction, chosen by simulating sampled weather. Proposed, not applied")
def irrigation_plan(body: PlanIn, ctx: Ctx = Depends(auth("plan:run")), idem: str | None = IdemKey):
    def work(c):
        st = state(c)
        w, now = st["w"], st["now"]
        sw_now = [balance(st, k)["sw"][-1] for k in range(len(w["fields"]))]
        futures = [tuple(a[now:] for a in world.weather([w["seed"], 500 + k])) for k in range(body.futures)]
        p = engine.plan(w, sw_now, futures, now, body.restriction)
        pid = uuid.uuid7()
        c.execute("INSERT INTO irrigation_plans (id, tenant_id, farm_id, restriction, from_day, summary, created_by) VALUES (%s,%s,%s,%s,%s,%s,%s)", [pid, ctx.tenant_id, st["farm"]["id"], body.restriction, now, Jsonb(p), ctx.actor_id])
        c.execute("UPDATE recommendations SET status = 'superseded' WHERE type = 'irrigation' AND status = 'proposed'")
        recs = []
        for f, mine, fixed in zip(w["fields"], p["plan"]["per_field"], p["fixed_schedule"]["per_field"]):
            rid = uuid.uuid7()
            c.execute("INSERT INTO recommendations (id, tenant_id, field_id, type, valid_from, valid_to, action, expected_gain, evidence, plan_id) VALUES (%s,%s,%s,'irrigation',%s,%s,%s,%s,%s,%s)",
                      [rid, ctx.tenant_id, fid(ctx.tenant_id, f["index"]), on_day(now), on_day(world.DAYS), Jsonb({"budget_mm": mine["budget_mm"], "trigger": f"water {engine.EVENT_MM} mm when the field's soil is below {engine.TRIGGER:.0%} of capacity, until the budget is spent"}),
                       Jsonb({"vs_fixed_schedule": {k_: round(mine[k_] - fixed[k_], 1) for k_ in ("water_mm", "yield_t", "revenue", "water_cost", "profit")}}),
                       Jsonb({"futures": len(futures), "soil_water_share_now": round(float((sw_now[f["index"]] / f["cap"]).mean()), 3), "how": "each budget played through the soil-water model on the sampled futures; the budgets are the combination with the highest expected profit under the cap"}), pid])
            recs.append({"recommendation_id": rid, "field": f["name"], "crop": f["crop"], **mine})
        audit.record(c, ctx, "irrigation.planned", "irrigation_plan", pid, {"restriction": body.restriction, "water_mm": p["plan"]["water_mm"], "fixed_water_mm": p["fixed_schedule"]["water_mm"]})
        s = {k_: round(100 * (p["plan"][k_] / p["fixed_schedule"][k_] - 1), 1) for k_ in ("water_mm", "yield_t", "revenue", "water_cost", "profit")}
        cut = [{**v, "name": f["name"]} for f, v in zip(w["fields"], p["fixed_schedule"]["per_field"])]
        return 201, {"plan_id": pid, "status": "proposed", **p, "change_pct": s, "recommendations": recs, "fixed_schedule_per_field": cut,
                     "how": f"water budgets from {min(engine.BUDGETS)} to {max(engine.BUDGETS)} mm per field, every combination under the cap scored on {len(futures)} sampled weather futures through the soil-water model"}
    return run(ctx, idem, body, work)


@app.get("/v1/recommendations", tags=["recommendations"], summary="(+) Every recommendation with its status and evidence")
def recommendations(ctx: Ctx = Depends(auth("farm:read"))):
    with db.tx(ctx.tenant_id) as c:
        rows = c.execute("SELECT r.id, f.name AS field, r.type, r.status, r.action, r.expected_gain, r.evidence, r.created_at, r.accepted_at FROM recommendations r JOIN fields f ON f.id = r.field_id ORDER BY r.created_at").fetchall()
    return jsonable_encoder({"items": rows})


@app.post("/v1/recommendations/{rec_id}/accept", tags=["recommendations"], summary="(+) An agronomist accepts a recommendation; for irrigation this puts the field's budget into effect")
def accept(rec_id: uuid.UUID, ctx: Ctx = Depends(auth("recommendations:accept")), idem: str | None = IdemKey):
    def work(c):
        r = c.execute("SELECT r.*, f.name FROM recommendations r JOIN fields f ON f.id = r.field_id WHERE r.id = %s FOR UPDATE OF r", [rec_id]).fetchone()
        if not r:
            raise Problem(404, "recommendation_not_found")
        if r["status"] != "proposed":
            raise Problem(409, "not_proposed", f"this recommendation is already {r['status']}")
        c.execute("UPDATE recommendations SET status = 'superseded' WHERE field_id = %s AND type = %s AND status = 'accepted'", [r["field_id"], r["type"]])
        c.execute("UPDATE recommendations SET status = 'accepted', accepted_by = %s, accepted_at = now() WHERE id = %s", [ctx.actor_id, rec_id])
        audit.record(c, ctx, "recommendation.accepted", "recommendation", rec_id, {"field": r["name"], "type": r["type"], "action": r["action"]})
        return 200, {"recommendation_id": rec_id, "field": r["name"], "type": r["type"], "status": "accepted", "action": r["action"]}
    return run(ctx, idem, {}, work)


# ---------------------------------------------------------------- scenario (replay against the simulator's truth)

@app.post("/v1/scenarios", tags=["scenarios"], summary="(+) Play the rest of the season as the weather really turns out: fixed schedule, fixed schedule cut by the restriction, and the accepted budgets. Checks the yield forecasts too")
def scenarios(ctx: Ctx = Depends(auth("scenarios:run"))):
    with db.tx(ctx.tenant_id) as c:
        st = state(c)
        plan = c.execute("SELECT * FROM irrigation_plans ORDER BY created_at DESC LIMIT 1").fetchone()
        accepted = {r["ordinal"]: r["action"]["budget_mm"] for r in c.execute("SELECT f.ordinal, r.action FROM recommendations r JOIN fields f ON f.id = r.field_id WHERE r.type = 'irrigation' AND r.status = 'accepted'")}
        forecasts = {r["ordinal"]: r for r in c.execute("SELECT DISTINCT ON (f.ordinal) f.ordinal, y.p10_t, y.p50_t, y.p90_t, y.baseline_t FROM yield_forecasts y JOIN fields f ON f.id = y.field_id ORDER BY f.ordinal, y.created_at DESC")}
    if not plan:
        raise Problem(409, "no_plan", "make an irrigation plan first: POST /v1/irrigation-plan")
    w, now = st["w"], st["now"]
    truth = world.season(w, SEASON_SEED)
    sw_now = [balance(st, k)["sw"][-1] for k in range(len(w["fields"]))]
    fixed = world.fixed_schedule()[now:]
    rules = {"Fixed schedule (ignores the restriction)": lambda k: fixed, f"Fixed schedule cut by {plan['restriction']:.0%} (the obvious rule)": lambda k: fixed * (1 - float(plan["restriction"])),
             "Accepted water budgets" if accepted else "Planned water budgets (not accepted)": lambda k: engine.policy(accepted.get(k, plan["summary"]["plan"]["per_field"][k]["budget_mm"]))}
    rows = []
    for name, rule in rules.items():
        per = []
        for f in w["fields"]:
            water, yld = engine.run(f, truth["et0"][now:], truth["rain"][now:], rule(f["index"]), sw_now[f["index"]], now, SEASON_SEED)
            per.append({"field": f["name"], **engine.value(f, yld, water)})
        rows.append({"name": name, "per_field": per, **{k_: round(sum(p[k_] for p in per), 1) for k_ in ("water_mm", "yield_t", "revenue", "water_cost", "profit")}})
    actual = {p["field"]: p["yield_t"] for p in rows[0]["per_field"]}                       # the forecasts assumed the fixed schedule would continue
    check = [{"field": f["name"], "forecast_p10": round(fc["p10_t"], 1), "forecast_p50": round(fc["p50_t"], 1), "forecast_p90": round(fc["p90_t"], 1), "baseline": round(fc["baseline_t"], 1), "actual_under_fixed_schedule": actual[f["name"]],
              "error_pct": round(100 * (fc["p50_t"] / actual[f["name"]] - 1), 1), "baseline_error_pct": round(100 * (fc["baseline_t"] / actual[f["name"]] - 1), 1), "inside_band": fc["p10_t"] <= actual[f["name"]] <= fc["p90_t"]} for f in w["fields"] if (fc := forecasts.get(f["index"]))]
    hot = world.HOTSPOT
    return jsonable_encoder({"what": "the simulator's hidden version of the rest of the season, which no model or plan was shown", "from_day": now, "rain_to_come_mm": round(float(truth["rain"][now:].sum()), 1), "restriction": float(plan["restriction"]), "rows": rows,
                             "yield_forecast_check": check, "hotspot_truth": {"field": w["fields"][hot["field"]]["name"], "onset_day": hot["onset"], "zones": [int(i) for i in np.flatnonzero(w["fields"][hot["field"]]["hotspot"])], "yield_loss_in_patch": hot["yield_loss"]}})
