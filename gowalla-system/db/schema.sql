CREATE TABLE IF NOT EXISTS checkins (
 user_id bigint NOT NULL CHECK(user_id BETWEEN 0 AND 999999999999999999),
 checkin_id uuid NOT NULL,
 checkin_time_utc timestamptz(6) NOT NULL,
 latitude numeric NOT NULL CHECK(latitude BETWEEN -90 AND 90),
 longitude numeric NOT NULL CHECK(longitude BETWEEN -180 AND 180),
 location_id bigint NOT NULL CHECK(location_id BETWEEN 0 AND 999999999999999999),
 content text NOT NULL DEFAULT '' CHECK(length(content)<=2000),
 geom geometry(Point,4326) GENERATED ALWAYS AS (ST_SetSRID(ST_MakePoint(longitude::float8,latitude::float8),4326)) STORED,
 source_type text NOT NULL CHECK(source_type IN ('manual','file')),
 import_task_id uuid,
 version integer NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 deleted_at timestamptz,
 PRIMARY KEY(user_id,checkin_id),
 UNIQUE(user_id,checkin_time_utc,latitude,longitude,location_id)
);
SELECT create_distributed_table('checkins','user_id') WHERE NOT EXISTS(SELECT 1 FROM pg_dist_partition WHERE logicalrelid='checkins'::regclass);
CREATE TABLE IF NOT EXISTS checkin_changes (
 user_id bigint NOT NULL, change_id uuid NOT NULL, checkin_id uuid NOT NULL,
 operation text NOT NULL, actor text NOT NULL, old_value jsonb, new_value jsonb,
 created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(user_id,change_id)
);
SELECT create_distributed_table('checkin_changes','user_id',colocate_with=>'checkins') WHERE NOT EXISTS(SELECT 1 FROM pg_dist_partition WHERE logicalrelid='checkin_changes'::regclass);
CREATE TABLE IF NOT EXISTS request_dedup (
 user_id bigint NOT NULL, request_key text NOT NULL, request_hash text NOT NULL,
 checkin_id uuid NOT NULL, response jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(user_id,request_key)
);
SELECT create_distributed_table('request_dedup','user_id',colocate_with=>'checkins') WHERE NOT EXISTS(SELECT 1 FROM pg_dist_partition WHERE logicalrelid='request_dedup'::regclass);
CREATE TABLE IF NOT EXISTS import_receipts (
 task_id uuid NOT NULL, chunk_no integer NOT NULL, chunk_hash text NOT NULL,
 input_rows bigint NOT NULL, inserted_rows bigint NOT NULL, duplicate_rows bigint NOT NULL,
 committed_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(task_id,chunk_no),
 CHECK(input_rows=inserted_rows+duplicate_rows)
);
SELECT create_distributed_table('import_receipts','task_id') WHERE NOT EXISTS(SELECT 1 FROM pg_dist_partition WHERE logicalrelid='import_receipts'::regclass);
CREATE TABLE IF NOT EXISTS import_tasks (
 task_id uuid PRIMARY KEY, filename text NOT NULL, source_sha256 text NOT NULL,
 source_bytes bigint NOT NULL, state text NOT NULL,
 raw_rows bigint NOT NULL DEFAULT 0, clean_rows bigint NOT NULL DEFAULT 0,
 removed_rows bigint NOT NULL DEFAULT 0, inserted_rows bigint NOT NULL DEFAULT 0,
 duplicate_rows bigint NOT NULL DEFAULT 0, error text, summary jsonb,
 cleaned_path text, drop_zero_zero boolean NOT NULL DEFAULT false,
 rule_version text NOT NULL DEFAULT 'group1-v2-adapter1',
 cancel_requested boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS checkins_user_time ON checkins(user_id,checkin_time_utc,checkin_id);
CREATE INDEX IF NOT EXISTS checkins_location_time ON checkins(location_id,checkin_time_utc,user_id,checkin_id);
CREATE INDEX IF NOT EXISTS checkins_time ON checkins(checkin_time_utc,user_id,checkin_id);
CREATE INDEX IF NOT EXISTS checkins_geom ON checkins USING gist(geom);
CREATE INDEX IF NOT EXISTS checkins_import ON checkins(import_task_id);
CREATE INDEX IF NOT EXISTS tasks_work ON import_tasks(state,created_at);
