# Evaluation

Everything here is measured on synthetic farms generated with seeds the demo does not use (`(101, 102, 103)`), 4 seasons each, with the
clock at day 90. Reproduce with `python -m fc.evaluate` (about a minute). The numbers say how well the methods recover what the
simulator hid. They are not a claim about a real farm: real NDVI has clouds, angles and soil showing through, real soils are
not a smooth map, and the soil-water model used for planning is here the same one that generated the data.

## 1. Is the stress patch found, and is anything else?

12 field-seasons carried a disease patch of 9 zones from day 70; 24 carried none. Images every 5 days, a fifth lost to cloud.

| | result |
|---|---|
| patches reported by day 90 | 11 of 12 |
| first reported, days after onset (median) | 15 |
| reports that were not the patch, all field-seasons | 0 |
| images on which the simple rule (NDVI below 0.7) flagged sound ground | 205 of 537 |

The method compares each zone with the field that day and with its own normal from early images, so sandy ground that is always
a little lower is not flagged; a fixed NDVI threshold flags it every time.

## 2. How good is the yield forecast at day 90?

Trained on 24 seasons, tested on 6 more (per farm), then applied to these 4 new seasons. The baseline is the crop's average yield.

| farm (seed) | test zones | zone error (t/ha) | zone error, average | field error | field error, average | zones inside the 10–90% band |
|---|---|---|---|---|---|---|
| 101 | 1080 | 0.227 | 0.485 | 2.1% | 2.0% | 68.9% |
| 102 | 1080 | 0.207 | 0.462 | 1.1% | 2.0% | 74.8% |
| 103 | 1080 | 0.219 | 0.427 | 1.8% | 1.7% | 71.2% |

On the 36 new field-seasons: field forecast error **1.5%** against **2.1%** for the crop average;
the field total fell inside its band 34 of 36 times (zones: 72.5%). The field band is the sum of
zone quantiles, which is wider than it should be when zones err independently; that is why it holds more often than 80%.

## 3. Does the water budget beat a flat cut?

A 25% restriction from day 90. Three ways to spend the rest of the season's water, played out with the weather as it really went:
the fixed schedule (which ignores the restriction), the fixed schedule cut by a quarter everywhere, and this system's budgets
(chosen on six sampled weather futures). Margin is revenue less water cost.

| farm | season | rain to come (mm) | fixed: water / yield / margin | flat cut: water / yield / margin | budgets: water / yield / margin |
|---|---|---|---|---|---|
| 101 | 0 | 89 | 600 / 1166 t / $256,584 | 450 / 1067 t / $237,992 | 450 / 1124 t / $250,299 |
| 101 | 1 | 109 | 600 / 1166 t / $256,380 | 450 / 1042 t / $231,858 | 450 / 1101 t / $244,420 |
| 101 | 2 | 133 | 600 / 1214 t / $267,456 | 450 / 1178 t / $263,955 | 450 / 1179 t / $263,345 |
| 101 | 3 | 156 | 600 / 1211 t / $267,522 | 450 / 1170 t / $262,412 | 450 / 1198 t / $269,242 |
| 102 | 0 | 50 | 600 / 1120 t / $249,033 | 450 / 980 t / $220,334 | 450 / 1021 t / $228,324 |
| 102 | 1 | 111 | 600 / 1166 t / $258,535 | 450 / 1077 t / $241,948 | 450 / 1089 t / $243,469 |
| 102 | 2 | 102 | 600 / 1216 t / $270,119 | 450 / 1156 t / $260,791 | 450 / 1156 t / $260,887 |
| 102 | 3 | 131 | 600 / 1214 t / $270,407 | 450 / 1154 t / $261,284 | 450 / 1147 t / $258,240 |
| 103 | 0 | 31 | 600 / 1067 t / $241,626 | 450 / 923 t / $211,689 | 450 / 977 t / $222,526 |
| 103 | 1 | 123 | 600 / 1176 t / $266,034 | 450 / 1138 t / $262,179 | 450 / 1172 t / $268,540 |
| 103 | 2 | 35 | 600 / 1133 t / $255,874 | 450 / 1010 t / $231,429 | 450 / 1030 t / $234,726 |
| 103 | 3 | 36 | 600 / 1086 t / $246,062 | 450 / 947 t / $217,656 | 450 / 990 t / $225,860 |

Over the 12 seasons the budgets gave **2.4%** more margin than the flat cut with the same water,
and **4.5%** less than the unrestricted schedule. The budgets won in 10 of 12 seasons.
The gain comes from where the water goes (corn pays most per millimetre) and from watering on soil state rather than on the
calendar. This is the best case for the planner: its soil-water model is the simulator's own.
