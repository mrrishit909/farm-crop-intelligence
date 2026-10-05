# Performance

Docker stack (one uvicorn process, one worker, Postgres 16) after the demo: 3 fields, 180 zones, 44 images, 813 probe readings.
Reproduce with `make demo`, then `make load-test`.

## Reads: field list, one field's health view, recommendations, in rotation, closed loop, 10 s per level

| Concurrency | Requests | Throughput | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|---|
| 1 | 2552 | 255.0 req/s | 3.4 ms | 6.4 ms | 6.9 ms | 0.00% |
| 8 | 2273 | 226.7 req/s | 29.9 ms | 61.2 ms | 86.3 ms | 0.00% |
| 32 | 1842 | 181.9 req/s | 132.3 ms | 176.2 ms | 189.6 ms | 0.00% |

Target from the blueprint: p95 under 500 ms for reads: met. The health view re-runs the field's water balance and detection on
every call (about 20 ms); it would be the first thing to cache.

## Compute (in-process, one core)

| Work | Time |
|---|---|
| Generate the farm and one season (3 fields, 150 days) | 0.05 s |
| Train the yield model: 30 seasons simulated, 4,320 zone-seasons, three gradient-boosted fits | 1.5 s |
| Detect hotspots from 15 images of one field | under 5 ms |
| Irrigation plan: 13 budgets x 3 fields x 6 weather futures through the water balance, then every combination | 0.7 s |
| Evaluation: three farms, twelve seasons | about 25 s |

Not measured: a stream of images and readings over a season. The blueprint's scale (thousands of fields, drone rasters at
centimetre resolution) is beyond this slice.
