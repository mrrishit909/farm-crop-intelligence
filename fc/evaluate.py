"""Measure detection, the yield model and the irrigation plans on farms and seasons the demo never uses. Writes docs/evaluation.md.

    python -m fc.evaluate
"""
import pathlib

import numpy as np

from . import engine, world

OUT = pathlib.Path(__file__).resolve().parents[1] / "docs" / "evaluation.md"
SEEDS = (101, 102, 103)
SEASONS = 4
NOW = world.NOW


def table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def pct(x):
    return f"{100 * x:.1f}%"


def main():
    det, model_rows, fc_rows, plan_rows = [], [], [], []
    for seed in SEEDS:
        w, m = world.build(seed), engine.model(seed)
        k = m["metrics"]
        model_rows.append([seed, k["tested_on_zones"], k["zone_mae_t_ha"], k["zone_mae_baseline_t_ha"], f"{k['field_error_pct']}%", f"{k['field_error_baseline_pct']}%", pct(k["inside_10_90_band"])])
        for s in range(SEASONS):
            season = 7000 + s
            truth = world.season(w, season)
            # detection: image by image, when is the patch first reported, and is anything else ever reported?
            for f, g in zip(w["fields"], truth["fields"]):
                imgs = world.images(g["ndvi"], 300 + seed + s * 7 + f["index"])
                days = sorted(d for d in imgs if d <= NOW)
                first, wrong, simple_wrong = None, 0, 0
                for i in range(3, len(days) + 1):
                    clusters, _ = engine.detect({d: imgs[d] for d in days[:i]})
                    truth_zones = set(np.flatnonzero(f["hotspot"]).tolist()) if "hotspot" in f else set()
                    for cl in clusters:
                        if truth_zones and set(cl["zones"]) <= truth_zones:
                            first = first or days[i - 1]
                        else:
                            wrong += 1
                    simple_wrong += len(set(engine.simple_flags(imgs[days[i - 1]])) - truth_zones) > 0
                det.append({"patch": "hotspot" in f, "first": first, "wrong": wrong, "simple_wrong": simple_wrong, "images": len(days)})
            # yield forecast at day 90 against the harvest under the fixed schedule
            for f, g in zip(w["fields"], truth["fields"]):
                imgs = world.images(g["ndvi"], 300 + seed + s * 7 + f["index"])
                p50, p10, p90 = engine.forecast(m, f, {d: v for d, v in imgs.items() if d <= NOW}, truth["et0"], truth["rain"], world.fixed_schedule())
                a = g["yield"].sum()
                fc_rows.append({"err": abs(p50.sum() / a - 1), "base": abs(m["baseline"][f["crop"]] * world.N / a - 1), "inside": p10.sum() <= a <= p90.sum(), "zone_inside": float(((p10 <= g["yield"]) & (g["yield"] <= p90)).mean())})
            # irrigation under a 25% restriction: plan against the fixed schedule and its flat cut, as the weather really goes
            sw_now = [g["sw"][NOW - 1] for g in truth["fields"]]
            futures = [tuple(a[NOW:] for a in world.weather([seed, 500 + k_])) for k_ in range(6)]
            p = engine.plan(w, sw_now, futures, NOW, 0.25)
            fixed = world.fixed_schedule()[NOW:]
            res = {}
            for name, rule in (("fixed", lambda f: fixed), ("flat cut", lambda f: fixed * 0.75), ("budgets", lambda f: engine.policy(p["plan"]["per_field"][f["index"]]["budget_mm"]))):
                per = [engine.value(f, *reversed(engine.run(f, truth["et0"][NOW:], truth["rain"][NOW:], rule(f), sw_now[f["index"]], NOW, season))) for f in w["fields"]]
                res[name] = {k_: sum(x[k_] for x in per) for k_ in ("water_mm", "yield_t", "profit")}
            plan_rows.append((seed, s, round(float(truth["rain"][NOW:].sum())), res))
    patches = [d for d in det if d["patch"]]
    found = [d for d in patches if d["first"]]
    doc = f"""# Evaluation

Everything here is measured on synthetic farms generated with seeds the demo does not use (`{SEEDS}`), {SEASONS} seasons each, with the
clock at day {NOW}. Reproduce with `python -m fc.evaluate` (about a minute). The numbers say how well the methods recover what the
simulator hid. They are not a claim about a real farm: real NDVI has clouds, angles and soil showing through, real soils are
not a smooth map, and the soil-water model used for planning is here the same one that generated the data.

## 1. Is the stress patch found, and is anything else?

{len(patches)} field-seasons carried a disease patch of 9 zones from day {world.HOTSPOT["onset"]}; {len(det) - len(patches)} carried none. Images every {world.IMG_EVERY} days, a fifth lost to cloud.

| | result |
|---|---|
| patches reported by day {NOW} | {len(found)} of {len(patches)} |
| first reported, days after onset (median) | {np.median([d["first"] - world.HOTSPOT["onset"] for d in found]):.0f} |
| reports that were not the patch, all field-seasons | {sum(d["wrong"] for d in det)} |
| images on which the simple rule (NDVI below {engine.SIMPLE_NDVI}) flagged sound ground | {sum(d["simple_wrong"] for d in det)} of {sum(d["images"] for d in det)} |

The method compares each zone with the field that day and with its own normal from early images, so sandy ground that is always
a little lower is not flagged; a fixed NDVI threshold flags it every time.

## 2. How good is the yield forecast at day {NOW}?

Trained on 24 seasons, tested on 6 more (per farm), then applied to these {SEASONS} new seasons. The baseline is the crop's average yield.

{table(["farm (seed)", "test zones", "zone error (t/ha)", "zone error, average", "field error", "field error, average", "zones inside the 10–90% band"], model_rows)}

On the {len(fc_rows)} new field-seasons: field forecast error **{pct(np.mean([r["err"] for r in fc_rows]))}** against **{pct(np.mean([r["base"] for r in fc_rows]))}** for the crop average;
the field total fell inside its band {sum(r["inside"] for r in fc_rows)} of {len(fc_rows)} times (zones: {pct(np.mean([r["zone_inside"] for r in fc_rows]))}). The field band is the sum of
zone quantiles, which is wider than it should be when zones err independently; that is why it holds more often than 80%.

## 3. Does the water budget beat a flat cut?

A 25% restriction from day {NOW}. Three ways to spend the rest of the season's water, played out with the weather as it really went:
the fixed schedule (which ignores the restriction), the fixed schedule cut by a quarter everywhere, and this system's budgets
(chosen on six sampled weather futures). Margin is revenue less water cost.

{table(["farm", "season", "rain to come (mm)", "fixed: water / yield / margin", "flat cut: water / yield / margin", "budgets: water / yield / margin"],
       [[sd, s, rain, *[f"{res[n]['water_mm']:.0f} / {res[n]['yield_t']:.0f} t / ${res[n]['profit']:,.0f}" for n in ("fixed", "flat cut", "budgets")]] for sd, s, rain, res in plan_rows])}

Over the {len(plan_rows)} seasons the budgets gave **{pct(np.mean([r["budgets"]["profit"] / r["flat cut"]["profit"] - 1 for *_, r in plan_rows]))}** more margin than the flat cut with the same water,
and **{pct(1 - np.mean([r["budgets"]["profit"] / r["fixed"]["profit"] for *_, r in plan_rows]))}** less than the unrestricted schedule. The budgets won in {sum(r["budgets"]["profit"] > r["flat cut"]["profit"] for *_, r in plan_rows)} of {len(plan_rows)} seasons.
The gain comes from where the water goes (corn pays most per millimetre) and from watering on soil state rather than on the
calendar. This is the best case for the planner: its soil-water model is the simulator's own.
"""
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(doc)
    print(doc)


if __name__ == "__main__":
    main()
