"""An invented farm: three fields of 60 one-hectare zones each (corn, soybean, wheat), a 150-day season of weather, a daily
soil-water balance per zone, satellite-like NDVI images every five days, and the yield each zone finally gives. Everything
is a pure function of a seed. Day 0 is planting; the demo stands at day 90."""
import functools

import numpy as np

NX, NY = 10, 6
N = NX * NY
DAYS = 150
NOW = 90
IMG_EVERY = 5
CROPS = {"corn": {"kc_mid": 1.15, "y_pot": 11.0, "price": 180}, "soybean": {"kc_mid": 1.10, "y_pot": 3.6, "price": 450}, "wheat": {"kc_mid": 1.10, "y_pot": 7.0, "price": 220}}
FIELDS = [("North 40", "corn"), ("Creek", "soybean"), ("Hill", "wheat")]
WATER_COST = 0.5                   # dollars per mm on one hectare (10 m3)
FIXED = {"every": 5, "mm": 25, "from_day": 30, "to_day": 130}       # the farm's standing schedule
HOTSPOT = {"field": 1, "x0": 6, "y0": 1, "w": 3, "h": 3, "onset": 70, "ndvi_per_day": 0.012, "yield_loss": 0.35}      # a patch of disease in the soybean field
PROBES = [12, 27, 45]              # zones with a soil-moisture probe, in every field


def kc(day, crop):
    """Crop coefficient through the season: establishment, full canopy, ripening."""
    mid = CROPS[crop]["kc_mid"]
    return np.interp(day, [0, 25, 55, 110, DAYS], [0.3, 0.45, mid, mid, 0.45])


def canopy(day):
    return np.interp(day, [0, 20, 50, 110, 130, DAYS], [0.08, 0.3, 0.95, 1.0, 0.7, 0.35])


def sensitivity(day):
    """How much a day of water stress costs in yield: flowering and grain fill matter most."""
    return np.interp(day, [0, 40, 60, 95, 120, DAYS], [0.2, 0.4, 1.0, 1.0, 0.5, 0.2])


def weather(seed, days=DAYS):
    """Daily reference evapotranspiration (mm) and rain (mm). -> et0[days], rain[days]"""
    r = np.random.default_rng(seed)
    d = np.arange(days)
    et0 = 4.2 + 2.0 * np.sin((d - 20) / days * np.pi) + r.normal(0, 0.5, days)
    rain = np.where(r.random(days) < 0.12, r.gamma(1.6, 8.0, days), 0.0)
    return et0.clip(1.5), rain.round(1)


@functools.lru_cache(maxsize=8)
def build(seed=17):
    r = np.random.default_rng(seed)
    xs, ys = np.meshgrid(np.arange(NX), np.arange(NY), indexing="xy")
    fields = []
    for k, (name, crop) in enumerate(FIELDS):
        a, b = r.uniform(0.5, 1.5, 2)
        wave = np.sin(a * xs.ravel() / NX * np.pi + r.uniform(0, 3)) * np.cos(b * ys.ravel() / NY * np.pi + r.uniform(0, 3))
        cap = (115 + 35 * wave + r.normal(0, 6, N)).clip(65, 165)                 # soil water capacity in mm: sandy patches hold less
        fert = (0.95 + 0.004 * (cap - 115) + r.normal(0, 0.02, N)).clip(0.8, 1.08)  # and grow a little less
        fields.append({"index": k, "name": name, "crop": crop, "cap": cap, "fert": fert, "x": xs.ravel(), "y": ys.ravel(), "area_ha": N})
    hot = np.zeros(N, bool)
    h = HOTSPOT
    hot[(xs.ravel() >= h["x0"]) & (xs.ravel() < h["x0"] + h["w"]) & (ys.ravel() >= h["y0"]) & (ys.ravel() < h["y0"] + h["h"])] = True
    fields[h["field"]]["hotspot"] = hot
    return {"seed": seed, "fields": fields}


def fixed_schedule(days=DAYS):
    irr = np.zeros(days)
    irr[FIXED["from_day"]:FIXED["to_day"]:FIXED["every"]] = FIXED["mm"]
    return irr


def grow(field, et0, rain, irr, hotspot=None, noise_seed=0, sw0=None, start=0):
    """Run the soil-water balance for one field from `start` to the end of the weather given.
    irr: mm applied per day (same for every zone). -> dict with daily soil water [days, N], stress [days, N], ndvi [days, N], yield [N]"""
    r = np.random.default_rng([field["index"], noise_seed])
    days, cap = len(et0), field["cap"]
    sw = np.empty((days + 1, N))
    sw[0] = cap * 0.9 if sw0 is None else sw0
    stress, ndvi = np.zeros((days, N)), np.zeros((days, N))
    hot = field.get("hotspot") if hotspot is None else hotspot
    for t in range(days):
        day = start + t
        ks = np.clip(sw[t] / (0.5 * cap), 0, 1)                                    # transpiration falls once the soil is half empty
        eta = kc(day, field["crop"]) * et0[t] * ks
        stress[t] = 1 - ks
        sw[t + 1] = np.minimum(cap, sw[t] + rain[t] + irr[t] - eta).clip(0)
        recent = stress[max(0, t - 10):t + 1].mean(axis=0)
        sick = np.where(hot, np.clip((day - HOTSPOT["onset"]) * HOTSPOT["ndvi_per_day"], 0, 0.15), 0) if hot is not None else 0
        ndvi[t] = 0.15 + 0.7 * canopy(day) * np.sqrt(field["fert"]) * (1 - 0.5 * recent) - sick + r.normal(0, 0.02, N)
    w = sensitivity(np.arange(start, start + days))
    loss = (stress * w[:, None]).sum(axis=0) / w.sum()
    yld = CROPS[field["crop"]]["y_pot"] * field["fert"] * (1 - 0.9 * loss) * (1 + r.normal(0, 0.03, N))
    if hot is not None:
        yld = yld * np.where(hot, 1 - HOTSPOT["yield_loss"], 1)
    return {"sw": sw[1:], "stress": stress, "ndvi": ndvi.clip(0.05, 0.95), "yield": yld.clip(0), "eta_mm": None}


def season(w, seed, irr=None, hotspot_on=True):
    """One whole season for every field under a schedule (default: the farm's fixed one). -> {et0, rain, fields: [grow result]}"""
    et0, rain = weather([w["seed"], seed])
    irr = fixed_schedule() if irr is None else irr
    out = [grow(f, et0, rain, irr if np.ndim(irr) == 1 else irr[f["index"]], hotspot=(f.get("hotspot") if hotspot_on else np.zeros(N, bool)), noise_seed=seed) for f in w["fields"]]
    return {"et0": et0, "rain": rain, "fields": out}


def images(ndvi, seed):
    """The NDVI rasters a satellite would give: every IMG_EVERY days, some lost to cloud. -> {day: raster[N]}"""
    r = np.random.default_rng(seed)
    return {d: ndvi[d] for d in range(IMG_EVERY, len(ndvi), IMG_EVERY) if r.random() > 0.2}


def history(w, seasons=30):
    """Past seasons of this farm: some with a disease patch somewhere, under the fixed schedule."""
    out = []
    for s in range(seasons):
        out.append(season(w, 1000 + s, hotspot_on=(s % 3 == 0)))
    return out
