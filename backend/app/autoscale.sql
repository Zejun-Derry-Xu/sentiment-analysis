-- Autoscaling state (migration 8). Only adds tables and columns, so main ignores it.
CREATE TABLE autoscale_settings (
 id boolean PRIMARY KEY DEFAULT true CHECK (id),
 enabled boolean NOT NULL DEFAULT true,
 active jsonb NOT NULL DEFAULT '{}',
 heartbeat timestamptz
);
INSERT INTO autoscale_settings DEFAULT VALUES;
CREATE TABLE autoscale_samples (
 at timestamptz NOT NULL DEFAULT clock_timestamp(),
 pools jsonb NOT NULL
);
CREATE INDEX autoscale_samples_at ON autoscale_samples(at);
CREATE TABLE autoscale_events (
 id bigserial PRIMARY KEY,
 at timestamptz NOT NULL DEFAULT clock_timestamp(),
 pool text NOT NULL,
 action text NOT NULL CHECK (action IN ('up','down')),
 replicas integer NOT NULL,
 backlog integer NOT NULL
);
ALTER TABLE load_runs
 ADD COLUMN size integer NOT NULL DEFAULT 100 CHECK (size IN (100,300,1000)),
 ADD COLUMN mode text NOT NULL DEFAULT 'baseline' CHECK (mode IN ('baseline','autoscale')),
 ADD COLUMN summary jsonb;
ALTER TABLE load_samples DROP CONSTRAINT load_samples_sample_check;
ALTER TABLE load_samples ADD CONSTRAINT load_samples_sample_check CHECK (sample BETWEEN 1 AND 1000);
