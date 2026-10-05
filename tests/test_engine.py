"""Unit tests for the simulator, detection, the yield model and the planner: no database."""
import numpy as np
import pytest

from fc import engine, world

W = world.build()
S = world.season(W, 1)
NOW = world.NOW


def test_world_is_deterministic_and_plausible():
    again = world.season(W, 1)
    assert all(np.array_equal(a["yield"], b["yield"]) for a, b in zip(S["fields"], again["fields"])) and np.array_equal(S["rain"], again["rain"])
    for f, g in zip(W["fields"], S["fields"]):
        assert g["ndvi"].shape == (world.DAYS, world.N) and (0 < g["yield"]).all() and g["yield"].mean() < world.CROPS[f["crop"]]["y_pot"] and (g["sw"] <= f["cap"] + 1e-6).all()
    dry = world.season(W, 1, irr=np.zeros(world.DAYS))
    assert all(d["yield"].mean() < g["yield"].mean() * 0.8 for d, g in zip(dry["fields"], S["fields"]))        # water matters


def test_the_disease_patch_lowers_ndvi_and_yield_only_there():
    f, g = W["fields"][world.HOTSPOT["field"]], S["fields"][world.HOTSPOT["field"]]
    hot = f["hotspot"]
    assert hot.sum() == 9 and g["yield"][hot].mean() < 0.75 * g["yield"][~hot].mean() and g["ndvi"][100][hot].mean() < g["ndvi"][100][~hot].mean() - 0.08
    assert abs(g["ndvi"][40][hot].mean() - g["ndvi"][40][~hot].mean()) < 0.04                                 # nothing to see before the onset
    clean = world.season(W, 1, hotspot_on=False)
    assert clean["fields"][1]["yield"][hot].mean() > g["yield"][hot].mean() * 1.3


def test_detection_finds_the_patch_and_nothing_else():
    for f, g in zip(W["fields"], S["fields"]):
        imgs = world.images(g["ndvi"], 5 + f["index"])
        clusters, z = engine.detect({d: v for d, v in imgs.items() if d <= 90})
        if "hotspot" in f:
            assert len(clusters) == 1 and clusters[0]["zones"] == sorted(np.flatnonzero(f["hotspot"]).tolist()) and clusters[0]["onset_day"] >= world.HOTSPOT["onset"]
        else:
            assert clusters == []
        assert engine.detect({d: v for d, v in imgs.items() if d <= 40})[0] == []                              # too early for anyone
    sandy = engine.simple_flags(world.images(S["fields"][0]["ndvi"], 5)[80])
    assert isinstance(sandy, list)


def test_yield_model_beats_the_crop_average_and_is_roughly_calibrated():
    m = engine.model(17)
    k = m["metrics"]
    assert k["zone_mae_t_ha"] < k["zone_mae_baseline_t_ha"] and k["field_error_pct"] < k["field_error_baseline_pct"] and 0.65 < k["inside_10_90_band"] < 0.9
    f, g = W["fields"][0], S["fields"][0]
    p50, p10, p90 = engine.forecast(m, f, world.images(g["ndvi"], 5), S["et0"], S["rain"], world.fixed_schedule())
    assert (p10 <= p90).all() and abs(p50.sum() / g["yield"].sum() - 1) < 0.1


def test_budget_rule_never_exceeds_its_budget_and_more_water_means_more_yield():
    f = W["fields"][0]
    sw0 = S["fields"][0]["sw"][NOW - 1]
    waters, yields = [], []
    for b in (0, 100, 200, 300):
        water, yld = engine.run(f, S["et0"][NOW:], S["rain"][NOW:], engine.policy(b), sw0, NOW)
        assert water <= b + 1e-9
        waters.append(water)
        yields.append(yld.sum())
    assert waters == sorted(waters) and yields == sorted(yields) and yields[-1] > yields[0] * 1.1


def test_plan_respects_the_cap_and_beats_a_flat_cut_in_expectation():
    sw_now = [g["sw"][NOW - 1] for g in S["fields"]]
    futures = [tuple(a[NOW:] for a in world.weather([17, 500 + k])) for k in range(3)]
    p = engine.plan(W, sw_now, futures, NOW, 0.25)
    assert p["plan"]["water_mm"] <= p["water_cap_mm"] + 1e-6 and p["water_cap_mm"] == pytest.approx(0.75 * p["fixed_schedule"]["water_mm"])
    assert p["plan"]["profit"] > 0.9 * p["fixed_schedule"]["profit"] and len(p["plan"]["per_field"]) == 3
    flat = sum(engine.value(f, np.mean([engine.run(f, e, r, world.fixed_schedule()[NOW:] * 0.75, sw_now[f["index"]], NOW, k)[1] for k, (e, r) in enumerate(futures)], axis=0), 150.0)["profit"] for f in W["fields"])
    assert p["plan"]["profit"] >= flat
