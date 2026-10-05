"""Stress-hotspot detection from NDVI images, the yield model, and irrigation planning by simulation over sampled weather."""
import functools

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from . import world

VERSION = "yield-gbm-1"
Z_FLAG = -3.0                 # a zone is flagged when its NDVI sits this many noise units below what it normally is, twice running
MIN_CLUSTER = 3
SIMPLE_NDVI = 0.70            # the obvious rule: any zone below this is "stressed"
EARLY = 40                    # images up to this day set each zone's normal offset from the field
BUDGETS = tuple(range(0, 301, 25))       # mm a field may get for the rest of the season
TRIGGER, EVENT_MM = 0.55, 25            # water when the soil is this empty, this much at a time
MAX_EVENT_MM = 40


def residuals(imgs):
    """Each zone's NDVI against the field that day and against its own normal. -> days, z [days, N]"""
    days = sorted(imgs)
    rast = np.array([imgs[d] for d in days])
    rel = rast - np.median(rast, axis=1, keepdims=True)
    early = [i for i, d in enumerate(days) if d <= EARLY] or [0]
    offset = rel[early].mean(axis=0)
    sigma = max(0.012, float(rel[early].std()))
    return days, (rel - offset) / sigma


def detect(imgs, nx=world.NX, ny=world.NY):
    """Clusters of zones that have fallen below their own normal on two consecutive images. -> (clusters, latest z)"""
    if len(imgs) < 3:
        return [], None
    days, z = residuals(imgs)
    flagged = (z < Z_FLAG)
    twice = flagged & np.vstack([np.zeros((1, z.shape[1]), bool), flagged[:-1]])
    first = np.where(twice.any(axis=0), twice.argmax(axis=0), -1)
    now = twice[-1]
    clusters, seen = [], set()
    for start in np.flatnonzero(now):
        if start in seen:
            continue
        todo, cells = [start], []
        while todo:
            c = todo.pop()
            if c in seen or not now[c]:
                continue
            seen.add(c)
            cells.append(int(c))
            x, y = c % nx, c // nx
            todo += [c + dx + dy * nx for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)) if 0 <= x + dx < nx and 0 <= y + dy < ny]
        if len(cells) >= MIN_CLUSTER:
            cells.sort()
            clusters.append({"zones": cells, "onset_day": int(days[first[cells].min()]), "mean_z": round(float(z[-1, cells].mean()), 2), "ndvi_drop": round(float(-z[-1, cells].mean() * 0.02), 3), "score": round(float(min(1, -z[-1, cells].mean() / 6)), 2)})
    return clusters, z[-1]


def simple_flags(raster):
    return [int(i) for i in np.flatnonzero(raster < SIMPLE_NDVI)]


def features(field, imgs, et0, rain, irr, now=world.NOW):
    """One row per zone from what is known by `now`: soil, the images so far, and the water balance so far."""
    g = world.grow(field, et0[:now], rain[:now], irr[:now], hotspot=np.zeros(world.N, bool))
    days = sorted(d for d in imgs if d <= now)
    rast = np.array([imgs[d] for d in days])
    early = rast[[i for i, d in enumerate(days) if d <= EARLY] or [0]].mean(axis=0)
    _, z = residuals({d: imgs[d] for d in days}) if len(days) >= 3 else (None, np.zeros((1, world.N)))
    crop = [float(field["crop"] == c) for c in world.CROPS]
    w = world.sensitivity(np.arange(now))
    return np.column_stack([np.tile(crop, (world.N, 1)), field["cap"], early, rast.mean(axis=0), rast[-1], z[-1], (g["stress"] * w[:, None]).sum(axis=0) / w.sum(), g["stress"].mean(axis=0),
                            np.full(world.N, rain[:now].sum()), np.full(world.N, et0[:now].sum()), np.full(world.N, irr[:now].sum())])


@functools.lru_cache(maxsize=4)
def model(seed, seasons=30, test=6):
    """Train on past seasons, test on the last `test`. Baseline: the crop's average yield over the training seasons."""
    w, hist = world.build(seed), world.history(world.build(seed), seasons)
    rows, ys, crops = [], [], []
    for k, s in enumerate(hist):
        for f, g in zip(w["fields"], s["fields"]):
            rows.append(features(f, world.images(g["ndvi"], 100 + k * 7 + f["index"]), s["et0"], s["rain"], world.fixed_schedule()))
            ys.append(g["yield"])
            crops += [f["crop"]] * world.N
    per = world.N * len(w["fields"])
    x, y, crops = np.vstack(rows), np.concatenate(ys), np.array(crops)
    cut = per * (seasons - test)
    fit = lambda **kw: HistGradientBoostingRegressor(max_iter=250, learning_rate=0.05, max_depth=4, random_state=0, **kw).fit(x[:cut], y[:cut])      # noqa: E731
    m = {"mean": fit(loss="absolute_error"), "lo": fit(loss="quantile", quantile=0.1), "hi": fit(loss="quantile", quantile=0.9)}
    m["baseline"] = {c: float(y[:cut][crops[:cut] == c].mean()) for c in world.CROPS}
    pred, lo, hi = m["mean"].predict(x[cut:]), m["lo"].predict(x[cut:]), m["hi"].predict(x[cut:])
    base = np.array([m["baseline"][c] for c in crops[cut:]])
    yt = y[cut:]
    field_err = lambda p: float(np.mean([abs(p[i:i + world.N].sum() - yt[i:i + world.N].sum()) / yt[i:i + world.N].sum() for i in range(0, len(yt), world.N)]))      # noqa: E731
    m["metrics"] = {"trained_on_zones": int(cut), "tested_on_zones": int(len(yt)), "test_seasons": test, "zone_mae_t_ha": round(float(np.abs(yt - pred).mean()), 3), "zone_mae_baseline_t_ha": round(float(np.abs(yt - base).mean()), 3),
                    "field_error_pct": round(100 * field_err(pred), 1), "field_error_baseline_pct": round(100 * field_err(base), 1), "inside_10_90_band": round(float(((yt >= lo) & (yt <= hi)).mean()), 3)}
    return m


def forecast(m, field, imgs, et0, rain, irr, now=world.NOW):
    x = features(field, imgs, et0, rain, irr, now)
    return m["mean"].predict(x), m["lo"].predict(x), m["hi"].predict(x)


def policy(budget):
    """Irrigate EVENT_MM whenever the field's soil falls below TRIGGER of capacity, until the budget is spent."""
    left = [float(budget)]

    def rule(day, sw, cap):
        if left[0] <= 0 or sw.mean() >= TRIGGER * cap.mean() or day >= world.DAYS - 10:
            return 0.0
        mm = min(EVENT_MM, left[0], float((cap - sw).mean()))
        left[0] -= mm
        return mm
    return rule


def run(field, et0, rain, rule, sw0, start, noise_seed=0):
    """Play a field from `start` under an irrigation rule (callable or a fixed mm-per-day array). -> (water mm, yield per zone)"""
    days, cap = len(et0), field["cap"]
    if not callable(rule):
        g = world.grow(field, et0, rain, rule, hotspot=np.zeros(world.N, bool), noise_seed=noise_seed, sw0=sw0, start=start)
        return float(np.sum(rule)), g["yield"]
    sw, irr = sw0.copy(), np.zeros(days)
    for t in range(days):                                       # one day at a time, because the rule looks at today's soil
        irr[t] = rule(start + t, sw, cap)
        g = world.grow(field, et0[t:t + 1], rain[t:t + 1], irr[t:t + 1], hotspot=np.zeros(world.N, bool), noise_seed=noise_seed, sw0=sw, start=start + t)
        sw = g["sw"][-1]
    g = world.grow(field, et0, rain, irr, hotspot=np.zeros(world.N, bool), noise_seed=noise_seed, sw0=sw0, start=start)
    return float(irr.sum()), g["yield"]


def value(field, yld, water):
    c = world.CROPS[field["crop"]]
    return {"water_mm": round(water, 1), "yield_t": round(float(yld.sum()), 1), "revenue": round(float(yld.sum() * c["price"])), "water_cost": round(water * world.WATER_COST * field["area_ha"]), "profit": round(float(yld.sum() * c["price"]) - water * world.WATER_COST * field["area_ha"])}


def plan(w, sw_now, futures, now, restriction):
    """Choose an irrigation rule per field for the rest of the season so that expected profit over the sampled weather
    futures is highest with total water at most (1 - restriction) of what the fixed schedule would use.
    futures: [(et0[now:], rain[now:])]. -> dict"""
    fixed = world.fixed_schedule()[now:]
    options, base = [], []
    for f in w["fields"]:
        rows = []
        for budget in BUDGETS:
            outs = [run(f, e, r, policy(budget), sw_now[f["index"]], now, k) for k, (e, r) in enumerate(futures)]
            water = float(np.mean([o[0] for o in outs]))
            yld = np.mean([o[1] for o in outs], axis=0)
            rows.append({"budget_mm": budget, **value(f, yld, water)})
        outs = [run(f, e, r, fixed, sw_now[f["index"]], now, k) for k, (e, r) in enumerate(futures)]
        base.append(value(f, np.mean([o[1] for o in outs], axis=0), float(np.mean([o[0] for o in outs]))))
        options.append(rows)
    cap = (1 - restriction) * sum(b["water_mm"] for b in base)
    best = None
    for a in options[0]:
        for b in options[1]:
            for c in options[2]:
                pick = (a, b, c)
                if sum(p["budget_mm"] for p in pick) <= cap + 1e-9:
                    profit = sum(p["profit"] for p in pick)
                    if best is None or profit > best[0]:
                        best = (profit, pick)
    if best is None:                                            # even the driest rules break the cap: take the least water
        best = (0, tuple(min(rows, key=lambda r: r["budget_mm"]) for rows in options))
    chosen = best[1]
    tot = lambda rows, k: round(sum(r[k] for r in rows), 1)      # noqa: E731
    return {"restriction": restriction, "water_cap_mm": round(cap, 1), "futures": len(futures), "from_day": now,
            "fixed_schedule": {"per_field": base, "water_mm": tot(base, "water_mm"), "yield_t": tot(base, "yield_t"), "revenue": tot(base, "revenue"), "water_cost": tot(base, "water_cost"), "profit": tot(base, "profit")},
            "plan": {"per_field": list(chosen), "water_mm": tot(chosen, "water_mm"), "yield_t": tot(chosen, "yield_t"), "revenue": tot(chosen, "revenue"), "water_cost": tot(chosen, "water_cost"), "profit": tot(chosen, "profit")}}
