-- Domain model. Names follow the blueprint's schema; additions are marked (+). Zones (one-hectare grid cells) stand in for PostGIS geometry.

CREATE TABLE farms (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants UNIQUE, name text NOT NULL, timezone text NOT NULL, model_seed int NOT NULL, planted_on date NOT NULL, now_day int NOT NULL);   -- (+) seed, planting date, the season's clock
SELECT enable_tenant_rls('farms');

CREATE TABLE fields (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, farm_id uuid NOT NULL REFERENCES farms ON DELETE CASCADE, ordinal int NOT NULL, name text NOT NULL, area_ha numeric NOT NULL, nx int NOT NULL, ny int NOT NULL,
  UNIQUE (farm_id, ordinal));
SELECT enable_tenant_rls('fields');

CREATE TABLE crop_cycles (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, field_id uuid NOT NULL REFERENCES fields ON DELETE CASCADE, crop text NOT NULL, variety text NOT NULL, planted_on date NOT NULL, expected_harvest date NOT NULL);
SELECT enable_tenant_rls('crop_cycles');

CREATE TABLE zones (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, field_id uuid NOT NULL REFERENCES fields ON DELETE CASCADE, ordinal int NOT NULL, x int NOT NULL, y int NOT NULL, soil_capacity_mm real NOT NULL,   -- (+) the soil map
  UNIQUE (field_id, ordinal));
SELECT enable_tenant_rls('zones');

CREATE TABLE sensors (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, field_id uuid NOT NULL REFERENCES fields ON DELETE CASCADE, sensor_type text NOT NULL, zone_ordinal int NOT NULL, calibration jsonb NOT NULL DEFAULT '{}');
SELECT enable_tenant_rls('sensors');

CREATE TABLE sensor_readings (sensor_id uuid NOT NULL REFERENCES sensors ON DELETE CASCADE, ts timestamptz NOT NULL, value double precision NOT NULL, unit text NOT NULL, quality smallint NOT NULL DEFAULT 1, tenant_id uuid NOT NULL REFERENCES tenants,
  PRIMARY KEY (sensor_id, ts));
SELECT enable_tenant_rls('sensor_readings');

CREATE TABLE weather_days (tenant_id uuid NOT NULL REFERENCES tenants, farm_id uuid NOT NULL REFERENCES farms ON DELETE CASCADE, day int NOT NULL, et0_mm real NOT NULL, rain_mm real NOT NULL, PRIMARY KEY (farm_id, day));   -- (+) the station record
SELECT enable_tenant_rls('weather_days');

CREATE TABLE irrigation_log (tenant_id uuid NOT NULL REFERENCES tenants, field_id uuid NOT NULL REFERENCES fields ON DELETE CASCADE, day int NOT NULL, mm real NOT NULL, PRIMARY KEY (field_id, day));   -- (+) water applied so far
SELECT enable_tenant_rls('irrigation_log');

CREATE TABLE imagery_assets (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, field_id uuid NOT NULL REFERENCES fields ON DELETE CASCADE, source text NOT NULL, captured_at timestamptz NOT NULL, uri text NOT NULL, cloud_pct numeric NOT NULL,
  day int NOT NULL, ndvi real[] NOT NULL, UNIQUE (field_id, day));                                                                   -- (+) day and the NDVI raster itself
SELECT enable_tenant_rls('imagery_assets');

CREATE TABLE detections (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, imagery_id uuid NOT NULL REFERENCES imagery_assets ON DELETE CASCADE, field_id uuid NOT NULL REFERENCES fields ON DELETE CASCADE, class text NOT NULL, score numeric NOT NULL,
  zones int[] NOT NULL, onset_day int NOT NULL, detail jsonb NOT NULL, model_version text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());   -- (+) zones instead of geom
SELECT enable_tenant_rls('detections');

CREATE TABLE yield_forecasts (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, field_id uuid NOT NULL REFERENCES fields ON DELETE CASCADE, day int NOT NULL, p10_t real NOT NULL, p50_t real NOT NULL, p90_t real NOT NULL, baseline_t real NOT NULL,
  per_zone jsonb NOT NULL, model_version text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());   -- (+)
SELECT enable_tenant_rls('yield_forecasts');

CREATE TABLE irrigation_plans (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, farm_id uuid NOT NULL REFERENCES farms ON DELETE CASCADE, restriction numeric NOT NULL, from_day int NOT NULL, summary jsonb NOT NULL, created_by uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());   -- (+)
SELECT enable_tenant_rls('irrigation_plans');

CREATE TABLE recommendations (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, field_id uuid NOT NULL REFERENCES fields ON DELETE CASCADE, type text NOT NULL CHECK (type IN ('scout','irrigation')), valid_from timestamptz NOT NULL, valid_to timestamptz NOT NULL,
  action jsonb NOT NULL, expected_gain jsonb NOT NULL, status text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','accepted','superseded')), evidence jsonb NOT NULL, plan_id uuid REFERENCES irrigation_plans,   -- (+) evidence, plan link
  created_at timestamptz NOT NULL DEFAULT now(), accepted_by uuid, accepted_at timestamptz);
SELECT enable_tenant_rls('recommendations');

CREATE TABLE yield_models (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, version text NOT NULL, metrics jsonb NOT NULL, trained_at timestamptz NOT NULL DEFAULT now());   -- (+)
SELECT enable_tenant_rls('yield_models');
