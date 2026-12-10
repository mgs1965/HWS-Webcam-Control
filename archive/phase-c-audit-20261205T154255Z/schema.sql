-- SQLite v3 production schema (read-only export)
CREATE INDEX idx_hws_raw_finalize ON hws_direct_raw_sample(finalized,source_epoch,sensor_id);
CREATE INDEX idx_observation_local ON observation(timestamp_local);
CREATE INDEX idx_observation_source ON observation(source_system_id,timestamp_utc);
CREATE INDEX idx_sensor_mapping_sensor
ON sensor_mapping(sensor_id, valid_from_utc);
CREATE INDEX idx_sensor_observation_sensor_time
ON sensor_observation(sensor_id, timestamp_utc);
CREATE INDEX idx_system_event_component
ON system_event(component, timestamp_utc);
CREATE INDEX idx_system_event_timestamp
ON system_event(timestamp_utc);
CREATE INDEX idx_weather_daily_observation_day
    ON weather_daily_observation(day_utc,timestamp_utc)
   ;
CREATE TABLE annual_summary (
    year INTEGER PRIMARY KEY,

    temperature_min REAL,
    temperature_max REAL,
    temperature_mean REAL,

    humidity_mean REAL,
    dew_point_mean REAL,

    pressure_min REAL,
    pressure_max REAL,
    pressure_mean REAL,

    rain_mm REAL,

    wind_gust_max_mph REAL,

    solar_max_wm2 REAL,
    uv_max REAL,

    ground_temperature_min REAL,
    ground_temperature_max REAL,
    ground_temperature_mean REAL,

    observation_count INTEGER NOT NULL,
    expected_observation_count INTEGER NOT NULL,
    completeness_pct REAL NOT NULL,

    complete_days INTEGER NOT NULL DEFAULT 0,
    incomplete_days INTEGER NOT NULL DEFAULT 0,

    complete_months INTEGER NOT NULL DEFAULT 0,
    incomplete_months INTEGER NOT NULL DEFAULT 0,

    frost_days INTEGER NOT NULL DEFAULT 0,
    rain_days INTEGER NOT NULL DEFAULT 0,

    is_partial_year INTEGER NOT NULL DEFAULT 0,
    is_closed INTEGER NOT NULL DEFAULT 1,

    quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE daily_summary(
 day TEXT PRIMARY KEY, temperature_min REAL,temperature_max REAL,temperature_mean REAL,
 humidity_mean REAL,dew_point_mean REAL,pressure_min REAL,pressure_max REAL,pressure_mean REAL,
 rain_mm REAL,wind_gust_max_mph REAL,solar_max_wm2 REAL,uv_max REAL,
 ground_temperature_min REAL,ground_temperature_max REAL,ground_temperature_mean REAL,
 observation_count INTEGER NOT NULL,expected_observation_count INTEGER NOT NULL,
 completeness_pct REAL NOT NULL,quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE derived_weather_observation(timestamp_utc INTEGER PRIMARY KEY,dew_point_c REAL,heat_index_c REAL,wet_bulb_c REAL,wind_chill_c REAL,lightning_distance REAL,lightning_energy REAL,quality_flags INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;
CREATE TABLE hourly_summary (
    hour_start_utc INTEGER PRIMARY KEY,

    temperature_min REAL,
    temperature_max REAL,
    temperature_mean REAL,

    humidity_mean REAL,
    dew_point_mean REAL,

    pressure_min REAL,
    pressure_max REAL,
    pressure_mean REAL,

    rain_mm REAL,

    wind_gust_max_mph REAL,

    solar_max_wm2 REAL,
    uv_max REAL,

    ground_temperature_min REAL,
    ground_temperature_max REAL,
    ground_temperature_mean REAL,

    observation_count INTEGER NOT NULL,
    expected_observation_count INTEGER NOT NULL,
    completeness_pct REAL NOT NULL,

    quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE hws_direct_live_conflict(
                timestamp_utc INTEGER NOT NULL,sensor_id INTEGER NOT NULL,
                existing_value REAL,new_value REAL,recorded_at TEXT NOT NULL,
                PRIMARY KEY(timestamp_utc,sensor_id));
CREATE TABLE hws_direct_live_receipt(
                timestamp_utc INTEGER NOT NULL,sensor_id INTEGER NOT NULL,
                source_time_utc TEXT NOT NULL,collected_at_utc TEXT NOT NULL,
                PRIMARY KEY(timestamp_utc,sensor_id));
CREATE TABLE hws_direct_minute_conflict(
  timestamp_utc INTEGER NOT NULL,sensor_id INTEGER NOT NULL,existing_value REAL,new_value REAL,
  sample_count INTEGER NOT NULL,recorded_at_utc TEXT NOT NULL,PRIMARY KEY(timestamp_utc,sensor_id));
CREATE TABLE hws_direct_raw_sample(
  sensor_id INTEGER NOT NULL REFERENCES sensor(id),source_epoch INTEGER NOT NULL,value REAL NOT NULL,
  quality_flags INTEGER NOT NULL,collected_at_utc TEXT NOT NULL,finalized INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(sensor_id,source_epoch));
CREATE TABLE import_batch(
 id INTEGER PRIMARY KEY, source_system_id INTEGER NOT NULL REFERENCES source_system(id),
 source_path TEXT NOT NULL, source_sha256 TEXT, selection_start TEXT, selection_end TEXT,
 started_at TEXT NOT NULL, completed_at TEXT, rows_read INTEGER NOT NULL DEFAULT 0,
 rows_inserted INTEGER NOT NULL DEFAULT 0, rows_updated INTEGER NOT NULL DEFAULT 0,
 rows_rejected INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, last_timestamp_utc INTEGER,
 message TEXT
);
CREATE TABLE meteobridge_health (
    timestamp_utc INTEGER PRIMARY KEY,

    cpu_load_percent REAL,
    uptime_hours REAL,

    storage_usage_percent REAL,
    ram_usage_percent REAL,

    power_consumption_w REAL,
    voltage_v REAL,
    current_a REAL,

    process_count INTEGER,

    data_age_seconds REAL,

    signal_min_db REAL,
    signal_max_db REAL,

    base_board_temperature_c REAL,
    rf_board_temperature_c REAL,

    quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE meteobridge_health_daily (
    day TEXT PRIMARY KEY,

    cpu_load_min REAL,
    cpu_load_max REAL,
    cpu_load_mean REAL,

    storage_usage_max REAL,
    ram_usage_max REAL,

    power_consumption_mean REAL,

    voltage_min REAL,
    voltage_max REAL,

    signal_min_db REAL,
    signal_max_db REAL,

    base_board_temperature_min REAL,
    base_board_temperature_max REAL,
    base_board_temperature_mean REAL,

    rf_board_temperature_min REAL,
    rf_board_temperature_max REAL,
    rf_board_temperature_mean REAL,

    observation_count INTEGER NOT NULL DEFAULT 0,

    quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE meteobridge_v3_conflict(
   source_sha256 TEXT NOT NULL,source_table TEXT NOT NULL,
   timestamp_utc INTEGER NOT NULL,sensor_id INTEGER NOT NULL,
   existing_value REAL,new_value REAL,noted_at TEXT NOT NULL,
   PRIMARY KEY(source_sha256,source_table,timestamp_utc,sensor_id)) WITHOUT ROWID;
CREATE TABLE meteobridge_v3_progress(
   source_sha256 TEXT NOT NULL,source_table TEXT NOT NULL,
   start_utc INTEGER NOT NULL,end_utc INTEGER NOT NULL,
   last_ts INTEGER,rows_read INTEGER NOT NULL DEFAULT 0,
   rows_inserted INTEGER NOT NULL DEFAULT 0,rows_conflicted INTEGER NOT NULL DEFAULT 0,
   completed INTEGER NOT NULL DEFAULT 0,updated_at TEXT NOT NULL,
   PRIMARY KEY(source_sha256,source_table,start_utc,end_utc)) WITHOUT ROWID;
CREATE TABLE monthly_summary (
    month TEXT PRIMARY KEY,

    temperature_min REAL,
    temperature_max REAL,
    temperature_mean REAL,

    humidity_mean REAL,
    dew_point_mean REAL,

    pressure_min REAL,
    pressure_max REAL,
    pressure_mean REAL,

    rain_mm REAL,

    wind_gust_max_mph REAL,

    solar_max_wm2 REAL,
    uv_max REAL,

    ground_temperature_min REAL,
    ground_temperature_max REAL,
    ground_temperature_mean REAL,

    observation_count INTEGER NOT NULL,
    expected_observation_count INTEGER NOT NULL,
    completeness_pct REAL NOT NULL,

    complete_days INTEGER NOT NULL DEFAULT 0,
    incomplete_days INTEGER NOT NULL DEFAULT 0,

    quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE observation(
 timestamp_utc INTEGER PRIMARY KEY, timestamp_local TEXT NOT NULL,
 source_system_id INTEGER NOT NULL REFERENCES source_system(id), import_batch_id INTEGER REFERENCES import_batch(id),
 source_resolution_minutes INTEGER NOT NULL DEFAULT 1,
 temperature_c REAL, humidity_percent REAL, dew_point_c REAL, pressure_hpa REAL,
 wind_speed_mph REAL, wind_gust_mph REAL, wind_direction_deg REAL,
 rain_interval_mm REAL, heat_index_c REAL, solar_radiation_wm2 REAL, uv_index REAL,
 indoor_temperature_c REAL, indoor_humidity_percent REAL, ground_temperature_c REAL,
 soil_wetness_cbar REAL, soil_temperature_c REAL, greenhouse_temperature_c REAL,
 quality_flags INTEGER NOT NULL DEFAULT 0,
 CHECK(humidity_percent IS NULL OR humidity_percent BETWEEN 0 AND 100),
 CHECK(pressure_hpa IS NULL OR pressure_hpa BETWEEN 850 AND 1100),
 CHECK(wind_direction_deg IS NULL OR wind_direction_deg BETWEEN 0 AND 360),
 CHECK(rain_interval_mm IS NULL OR rain_interval_mm >= 0)
) WITHOUT ROWID;
CREATE TABLE pi_health (
    timestamp_utc INTEGER PRIMARY KEY,

    cpu_temperature_c REAL,

    load_1m REAL,
    load_5m REAL,
    load_15m REAL,

    memory_total_mb REAL,
    memory_available_mb REAL,
    swap_used_mb REAL,

    camera_process_rss_mb REAL,
    weather_process_rss_mb REAL,
    dashboard_process_rss_mb REAL,

    disk_free_mb REAL,
    disk_usage_percent REAL,

    throttled_flags INTEGER,

    filesystem_read_only INTEGER,
    filesystem_error INTEGER,

    weather_data_age_seconds REAL,
    camera_data_age_seconds REAL,

    quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE pi_health_daily (
    day TEXT PRIMARY KEY,

    cpu_temperature_min REAL,
    cpu_temperature_max REAL,
    cpu_temperature_mean REAL,

    load_1m_max REAL,

    memory_available_min_mb REAL,
    swap_used_max_mb REAL,

    camera_process_rss_max_mb REAL,
    weather_process_rss_max_mb REAL,
    dashboard_process_rss_max_mb REAL,

    disk_free_min_mb REAL,
    disk_usage_max_percent REAL,

    throttled_event_count INTEGER NOT NULL DEFAULT 0,
    filesystem_error_count INTEGER NOT NULL DEFAULT 0,

    observation_count INTEGER NOT NULL DEFAULT 0,

    quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE quality_flag(bit INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, description TEXT NOT NULL);
CREATE TABLE rainfall_provenance (
 day_utc TEXT PRIMARY KEY,
 classification TEXT NOT NULL CHECK(classification IN ('RECONSTRUCTED_MINUTE','UNRESOLVED','AUTHORITATIVE_DAILY')),
 source_system_id INTEGER NOT NULL REFERENCES source_system(id),
 method TEXT NOT NULL,
 observation_count INTEGER,
 confidence TEXT NOT NULL CHECK(confidence IN ('PROVISIONAL','UNKNOWN','AUTHORITATIVE')),
 audit_reference TEXT NOT NULL,
 notes TEXT NOT NULL DEFAULT '',
 CHECK(observation_count IS NULL OR observation_count>=0));
CREATE TABLE repository_health (
    timestamp_utc INTEGER PRIMARY KEY,

    database_size_bytes INTEGER,
    wal_size_bytes INTEGER,

    latest_weather_timestamp_utc INTEGER,
    weather_lag_seconds INTEGER,

    last_backup_timestamp_utc INTEGER,

    quick_check_ok INTEGER,

    quality_flags INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE repository_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE schema_version(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE sensor (
    id INTEGER PRIMARY KEY,
    station_id INTEGER NOT NULL
        REFERENCES weather_station(id),
    code TEXT NOT NULL,
    measurement TEXT NOT NULL,
    unit TEXT,
    role TEXT NOT NULL DEFAULT 'primary',
    is_derived INTEGER NOT NULL DEFAULT 0
        CHECK(is_derived IN (0,1)),
    is_active INTEGER NOT NULL DEFAULT 1
        CHECK(is_active IN (0,1)),
    confidence TEXT NOT NULL DEFAULT 'confirmed',
    notes TEXT,
    UNIQUE(station_id, code)
);
CREATE TABLE sensor_mapping (
    id INTEGER PRIMARY KEY,
    sensor_id INTEGER NOT NULL
        REFERENCES sensor(id),
    physical_identity TEXT,
    valid_from_utc INTEGER,
    valid_to_utc INTEGER,
    confidence TEXT NOT NULL,
    evidence TEXT,
    notes TEXT,
    CHECK(
        valid_to_utc IS NULL
        OR valid_from_utc IS NULL
        OR valid_to_utc > valid_from_utc
    )
);
CREATE TABLE sensor_observation (
    timestamp_utc INTEGER NOT NULL,
    sensor_id INTEGER NOT NULL
        REFERENCES sensor(id),
    value REAL,
    min_value REAL,
    max_value REAL,
    min_timestamp_utc INTEGER,
    max_timestamp_utc INTEGER,
    source_resolution_minutes INTEGER NOT NULL DEFAULT 1,
    import_batch_id INTEGER
        REFERENCES import_batch(id),
    quality_flags INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(timestamp_utc, sensor_id)
) WITHOUT ROWID;
CREATE TABLE source_system(id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, description TEXT);
CREATE TABLE system_event (
    id INTEGER PRIMARY KEY,

    timestamp_utc INTEGER NOT NULL,

    component TEXT NOT NULL,
    severity TEXT NOT NULL,

    event_code TEXT NOT NULL,

    message TEXT,
    metadata_json TEXT
);
CREATE TABLE weather_daily(day_utc TEXT PRIMARY KEY,rain_today_mm REAL,wind_gust_max_today_mph REAL,sunshine_hours_today REAL,lightning_strikes_today REAL,updated_at_utc TEXT NOT NULL,quality_flags INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;
CREATE TABLE weather_daily_observation(
     timestamp_utc INTEGER PRIMARY KEY,
     day_utc TEXT NOT NULL,
     rain_today_mm REAL,
     wind_gust_max_today_mph REAL,
     sunshine_hours_today REAL,
     lightning_strikes_today REAL,
     quality_flags INTEGER NOT NULL DEFAULT 0
    ) WITHOUT ROWID
   ;
CREATE TABLE weather_station (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    manufacturer TEXT,
    model TEXT,
    role TEXT NOT NULL DEFAULT 'secondary',
    active INTEGER NOT NULL DEFAULT 1
        CHECK(active IN (0,1))
);
