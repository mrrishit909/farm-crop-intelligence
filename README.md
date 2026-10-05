# AI Agricultural Crop Intelligence & Farm Optimization Platform

For a farm business: it reads satellite NDVI images, soil probes and the weather record, finds a patch of crop in trouble before the
harvest shows it, forecasts each field's yield with a band, and under a water restriction spreads the remaining water across fields
where it earns most; every action is a recommendation an agronomist accepts.

Built from blueprint 2 of "Advanced Engineering Build Book, Volume III" as a **vertical slice**: the demo scenario end to end,
with the platform parts real and the rest listed under [Not built](#not-built-and-why).

**The farm, its weather, images, probes and yields come from a simulator in this repository. The soil-water model used for
planning is the one that generated the data, which is the best case. Prices and the water cost are my assumptions.**

## Run it

```bash
docker compose up --build        # migrates, seeds, serves http://localhost:8212/ui/ with one worker
docker compose run --rm test     # 14 tests against a throwaway database (about 10 s)
```

Open http://localhost:8212/ui/ and press **Run all steps** (about 5 seconds), or `make bootstrap demo`.
Demo tokens (local only): `farm-agronomist-demo`, `farm-analyst-demo`, `farm-viewer-demo`. Run `make reset` before a second demo run.

## The demo, step by step

1. Day 90 of the season on an invented farm: three fields of 60 one-hectare zones (corn, soybean, wheat), 90 days of weather, 810 probe readings, 300 mm applied on a fixed schedule, 41 NDVI images to day 80 (a fifth lost to cloud). A yield model trained on 24 past seasons and tested on 6: field error 1.2% against 2.3% for the crop's average; 76% of zones inside its 10–90% band.
2. Three probe readings arrive (one twice; the duplicate is ignored). The day-85 image is registered and detection runs over everything known: nine zones of the soybean field have fallen below their own normal on two images running, NDVI down 0.11, since day 80. Exactly the zones the simulator planted its disease in, from day 70. The obvious rule, NDVI below 0.70, flags seven of them and in other images flags sandy ground that is simply lower.
3. The soybean field: NDVI map, the detected patch, soil water in every zone against the probes (within 2 mm), and a scouting recommendation with its evidence.
4. Yield forecasts with bands: corn 603 t (574–629), soybean 176 t (168–188), wheat 382 t (368–399).
5. A 25% water restriction. Budgets of 175, 150 and 125 mm for corn, soybean and wheat, chosen by playing every combination through the soil-water model on six sampled weather futures.
6. The analyst who asked for the plan is refused; an agronomist accepts each field's budget.
7. The rest of the season as it really goes, with 160 mm of rain to come. Fixed schedule, ignoring the restriction: 1,204 t, margin $267,185. Fixed schedule cut by a quarter: 1,136 t, $256,309. The accepted budgets, same water as the cut: 1,176 t, $264,420. The yield forecasts against the harvest: corn −2.0%, soybean −9.9% (outside its band), wheat −2.8%; on this day the crop average did better on all three.
8. The audit log.

## Architecture

```mermaid
flowchart LR
  UI[Web UI: zone maps, tables] --> API
  subgraph API[FastAPI monolith]
    FS[field-service]
    SG[sensor-gateway<br/>probe readings]
    II[imagery-ingestion<br/>+ vision: hotspot detection]
    YS[yield-service]
    IO[irrigation-optimizer]
    RS[recommendation-service<br/>accept]
    SC[scenario: replay]
  end
  subgraph W[worker]
    LD[farm load + model training]
  end
  API -->|tenant tx, RLS| PG[(PostgreSQL 16)]
  W --> PG
```

| Piece | How it works |
|---|---|
| Simulator (`fc/world.py`) | Each field is a 10 x 6 grid of zones with a smooth soil-capacity map (sandy patches hold less and grow a little less). A daily soil-water balance per zone: rain and irrigation in, crop water use out, transpiration falling once the soil is half empty. Yield loses to stress, most during flowering. NDVI follows canopy, fertility and recent stress, with noise; a disease patch lowers it from its onset and takes 35% of the patch's yield. |
| Hotspot detection | Each zone's NDVI is compared with the field's median that day and with the zone's own normal offset from the early images. A zone more than three noise units below, on two consecutive images, is flagged; flagged neighbours form a cluster of at least three. A fixed threshold is kept beside it as the obvious rule. |
| Yield model | Gradient-boosted trees (median loss, with 10% and 90% quantile models) on soil capacity, early and mean NDVI, the latest image and its anomaly, the weighted stress so far from the water balance, and the season's rain, evaporative demand and irrigation. Trained on 24 past seasons, tested on 6. |
| Irrigation planner | A water budget per field for the rest of the season. Each budget is played through the soil-water model on six sampled weather futures with a simple rule (25 mm when the field's soil is below 55% of capacity, until the budget is spent); every combination under the farm cap is scored and the one with the highest expected margin wins. |
| Recommendations | Scouting and irrigation actions carry their evidence and expected gain and stay proposed until an agronomist accepts them; a new plan supersedes the old proposals. |
| Platform | Row-level security per farm business, Postgres job queue, Idempotency-Key replay, hash-chained audit log, `/metrics`. |

## Data model

`migrations/002_farm.sql` follows the blueprint (farms, fields, crop_cycles, sensors, sensor_readings, imagery_assets, detections,
recommendations); additions are marked `(+)`: zones (the soil map), weather_days, irrigation_log, yield_forecasts, irrigation_plans,
yield_models, and the NDVI raster stored on the image. Zone numbers stand in for PostGIS geometry.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/v1/imagery/register` | Register an NDVI raster; detection runs on everything known |
| POST | `/v1/telemetry/batch` | Probe readings; duplicates ignored |
| GET | `/v1/fields/{id}/health` | Latest image, hotspots, soil water by zone against the probes, stress, recommendations |
| POST | `/v1/fields/{id}/yield-forecast` | Yield with a 10–90% band beside the crop average |
| POST | `/v1/irrigation-plan` | (+) Farm-level water budgets under a restriction (the blueprint's per-field plan, allocated across fields) |
| POST | `/v1/recommendations/{id}/accept` | (+) An agronomist puts a recommendation into effect |
| POST | `/v1/scenarios` | (+) The rest of the season as it really goes, under each way of spending the water |
| POST | `/v1/farm:load` | (+) 202 + job: load a synthetic farm at day 90 |
| GET | `/v1/fields`, `/v1/recommendations` | (+) Lists |

Contract: [`docs/openapi.json`](docs/openapi.json). `POST /v1/fields` and `GET /v1/map/tiles` are not built.

## Measured

[`docs/evaluation.md`](docs/evaluation.md) (`python -m fc.evaluate`, three farms and twelve seasons the demo never uses) and
[`docs/performance.md`](docs/performance.md).

| Component | Result | Baseline |
|---|---|---|
| Disease patches reported by day 90 | 11 of 12, a median 15 days after onset | |
| Reports that were not the patch | 0 in 36 field-seasons | NDVI threshold: flagged sound ground on 205 of 537 images |
| Yield forecast, field error at day 90 | 1.5% | crop average: 2.1% |
| Field total inside its 10–90% band | 34 of 36 | zones: 72.5% (80% would be perfect) |
| Margin under a 25% restriction | 2.4% more than a flat cut, won 10 of 12 seasons | flat cut; unrestricted schedule: 4.5% more than the budgets |

Three things these numbers say plainly. Detection is the strong part: it waits for two images, so it reports about two weeks after
onset, and it never reported anything that was not the patch. The yield model beats the crop average only modestly, and on the demo
day it lost to it; nine zones of disease are a small part of a field, and most of the yield is set by weather still to come. The
planner's gain is real but small, and it is the best case, because its soil-water model is the simulator's own.

## The hardest tradeoff

The first irrigation planner chose, for each field, a trigger level and a refill share, and searched the combinations under the
cap. Under a 25% cut it kept watering corn and soybean and let the wheat go dry: in expectation that was the best use of the water,
and in the replay it lost to a flat cut in two seasons out of three. The problem was the shape of the choice: a trigger rule cannot
promise how much water it will use, so the search could not hold the cap in the real weather, and the coarse options left a whole
field without a middle way. The planner now chooses a water budget per field and a fixed rule for spending it, so the cap holds by
construction and deficit irrigation across all three fields is on the menu. It beat the flat cut in 10 of 12 seasons.

## Threat model (summary)

| Threat | Mitigation here | Gap |
|---|---|---|
| A recommendation acted on without a person | Everything is a proposal until an agronomist accepts it; the analyst role cannot | One accept per field; no second signature for large budgets |
| A bad raster poisoning detection | Length, range and date are checked; over 60% cloud is stored but never used; one image per field and day | No check that the raster is of the right field |
| Replayed or duplicated probe readings | Primary key on probe and time; a resend stores nothing; Idempotency-Key replay returns the stored response | No device authentication |
| One farm business seeing another's fields | Row-level security on every table; tested through the API and directly in the database | |
| Trusting the yield band | The band's coverage is measured and the demo shows a field outside it | The field band is the sum of zone quantiles, wider than it should be |

## Not built, and why

- **Real imagery and sensors** (Sentinel-2, Landsat, drones, MQTT): rasters arrive as arrays over HTTP, probes as JSON; the season is generated. The service rebuilds the soil map from the generator's seed rather than from the stored zones.
- **Segmentation and disease classifiers** (U-Net, XGBoost on imagery): detection is a statistical anomaly test on zone NDVI, which is all a 10 x 6 raster supports.
- **Model predictive control**: the planner picks budgets by simulation over sampled weather; it does not re-plan as the season moves on.
- **Nutrient plans, pests, variable-rate maps, insurance risk**: not started.
- **PostGIS and map tiles**: zones are grid cells drawn by the page.
- **Kafka, Redis, Airflow, OpenTelemetry, Grafana, MLflow, Terraform, CI, SSO, a Next.js front end**: not needed to prove the slice; no cloud account used.

## Commercial sketch

Buyer: commercial farms and agronomy groups. Pricing shape from the blueprint: per hectare a year, with an analytics tier and an API
for agronomy providers.

## Layout

```
core/        platform kit: db + RLS, jobs, audit chain, HTTP, scenario runner, load test
fc/          world (fields, weather, water balance, images, yields), engine (detection, yield model, planner), api, seed, evaluate
migrations/  forward-only SQL          web/   UI, scenario.json, demo.json (recorded run)
tests/       14 tests                  docs/  evaluation.md, performance.md, openapi.json
```
