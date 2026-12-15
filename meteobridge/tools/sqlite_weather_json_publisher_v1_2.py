#!/usr/bin/env python3
"""Read-only SQLite -> dashboard JSON publisher v1.2 for Harpenden Weather Station.

Reads harpenden_weather.db using SQLite mode=ro and writes generated JSON only.
Never contacts Meteobridge and never modifies SQLite. Initial release generates:
  weather-live.json          latest Davis canonical readings
  weather-stations.json      availability/latest observation for all 3 stations
  weather_daily_history.json    every completed day from daily_summary (all years)
  weather_data_quality.json     per-month completeness and rain gaps from daily_summary
  weather_minute_records.json   all-time Davis records with the minute they happened (live DB plus archive)
  weather_stations_compare.json 24h and 7d per-station series for overlay graphs
  weather_station.json       backwards-compatible current-weather subset
  weather_station_minute.json 90-minute Davis rolling series used by dashboard

Operational PRO2 telemetry and derived/daily stats are intentionally omitted
until stored canonically in SQLite; consumers see null/absent values, not guesses.
"""
import argparse
import datetime as dt
import json
import math
import os
import sqlite3
import tempfile
from pathlib import Path
from itertools import groupby
from urllib.parse import quote
UTC=dt.timezone.utc
# Dashboard field -> station, canonical sensor.
CURRENT={
 'temperature_c':(0,'th0temp'),'humidity_percent':(0,'th0hum'),
 'indoor_temperature_c':(0,'thb0temp'),'pressure_hpa':(0,'thb0seapress'),
 'wind_speed_mph':(0,'wind0avgwind'),'wind_gust_mph':(0,'wind0wind'),
 'wind_direction_deg':(0,'wind0dir'),'rain_rate_mm_h':(0,'rain0rate'),
 'solar_radiation_wm2':(0,'sol0rad'),'uv_index':(0,'uv0index'),
 'ground_temperature_c':(0,'t3temp'),'soil_temperature_c':(0,'th10temp'),
 'soil_wetness_cbar':(0,'th10hum'),'greenhouse_temperature_c':(0,'th11temp'),
}
# Fields historically used by weather_station_minute.json.
MINUTE_FIELDS={k:v for k,v in CURRENT.items() if k in {
 'temperature_c','indoor_temperature_c','humidity_percent','pressure_hpa',
 'wind_speed_mph','wind_gust_mph','wind_direction_deg','solar_radiation_wm2',
 'ground_temperature_c','soil_temperature_c','soil_wetness_cbar','greenhouse_temperature_c'}}
STATION_NAMES={0:'Davis Vantage Pro2 Plus',1:'Ecowitt Wittboy',2:'WeatherFlow Tempest'}
PRIMARY={0:'th0temp',1:'th1!0temp',2:'th2!0temp'}

# Field-level availability for confirmed Davis station-0 mappings.
# This describes reporting freshness only; it does not reinterpret wind
# measurement semantics.
STATION_FIELDS={
 0:{
  'temperature':('th0temp',),
  'humidity':('th0hum',),
  'pressure':('thb0seapress',),
  'wind':('wind0wind','wind0avgwind','wind0dir'),
  'rain':('rain0rate',),
  'solar':('sol0rad',),
  'uv':('uv0index',),
 }
}

class ReadOnlyConnection(sqlite3.Connection):
 has_archive=False

def connect_ro(path,archive=None):
 uri='file:'+quote(str(path.resolve()),safe='/')+'?mode=ro'
 c=sqlite3.connect(uri,uri=True,timeout=20,factory=ReadOnlyConnection);c.execute('PRAGMA query_only=ON')
 c.has_archive=False
 if archive is not None and Path(archive).is_file():
  # The pre-2023 archive is read-only history with the same sensor ids as the live DB.
  c.execute('ATTACH DATABASE ? AS archive',('file:'+quote(str(Path(archive).resolve()),safe='/')+'?mode=ro',));c.has_archive=True
 return c

def iso(ts):return dt.datetime.fromtimestamp(ts,UTC).isoformat().replace('+00:00','Z')
def finite(v):return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)
def atomic_json(path,obj):
 path.parent.mkdir(parents=True,exist_ok=True)
 fd,tmp=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=path.parent)
 try:
  with os.fdopen(fd,'w',encoding='utf-8') as f:
   json.dump(obj,f,separators=(',',':'),allow_nan=False);f.write('\n');f.flush();os.fsync(f.fileno())
  os.replace(tmp,path)
 finally:
  try:os.unlink(tmp)
  except FileNotFoundError:pass

def sensor_ids(c,mapping):
 catalogue={(st,code):sid for sid,st,code in c.execute('SELECT id,station_id,code FROM sensor')}
 missing=[v for v in mapping.values() if v not in catalogue]
 if missing:raise RuntimeError('Missing sensor mappings: '+repr(missing))
 return {field:catalogue[key] for field,key in mapping.items()},catalogue

def latest_values(c,ids,now,stale):
 out={};latest=0
 for field,sid in ids.items():
  row=c.execute('SELECT timestamp_utc,value,quality_flags FROM sensor_observation WHERE sensor_id=? ORDER BY timestamp_utc DESC LIMIT 1',(sid,)).fetchone()
  if row and finite(row[1]) and 0 <= now-row[0] <= stale:
   out[field]=row[1];latest=max(latest,row[0])
  else:out[field]=None
 return out,latest

def indoor_humidity_feed(c,catalogue,now,stale):
 sid=catalogue.get((0,'thb0hum'))
 values,latest=latest_values(c,{'indoor_humidity_percent':sid} if sid is not None else {},now,stale)
 value=values.get('indoor_humidity_percent')
 if value is None or not 0<=value<=100:
  value=None;latest=0
 return {'indoor_humidity_percent':value,'updated':iso(latest) if latest else None,
         'valid_until':iso(latest+stale) if latest else None,'source':'sqlite-v3'}

def station_status(c,catalogue,now,stale):
 out=[]
 for st,name in STATION_NAMES.items():
  sid=catalogue.get((st,PRIMARY[st]));row=None
  if sid:row=c.execute('SELECT timestamp_utc,value FROM sensor_observation WHERE sensor_id=? ORDER BY timestamp_utc DESC LIMIT 1',(sid,)).fetchone()
  last=row[0] if row else None
  age=(now-last) if last is not None else None
  item={'station_id':st,'name':name,'online':age is not None and age<=stale,
        'last_observation':iso(last) if last is not None else None,
        'age_seconds':age,'primary_temperature_c':row[1] if row and finite(row[1]) else None}
  field_map=STATION_FIELDS.get(st)
  if field_map:
   fields={}
   for field,codes in field_map.items():
    component_rows=[]
    for code in codes:
     component_sid=catalogue.get((st,code))
     component_row=None
     if component_sid:
      component_row=c.execute(
       'SELECT timestamp_utc FROM sensor_observation WHERE sensor_id=? AND value IS NOT NULL ORDER BY timestamp_utc DESC LIMIT 1',
       (component_sid,)
      ).fetchone()
     component_last=component_row[0] if component_row else None
     component_age=(now-component_last) if component_last is not None else None
     component_rows.append({
      'code':code,
      'online':component_age is not None and component_age<=stale,
      'last_observation':iso(component_last) if component_last is not None else None,
      'age_seconds':component_age,
     })
    valid_last=[x for x in component_rows if x['last_observation'] is not None]
    newest=min(valid_last,key=lambda x:x['age_seconds']) if valid_last else None
    fields[field]={
     'online':bool(component_rows) and all(x['online'] for x in component_rows),
     'last_observation':newest['last_observation'] if newest else None,
     'age_seconds':newest['age_seconds'] if newest else None,
     'components':component_rows,
    }
   item['fields']=fields
  out.append(item)
 return out

def minute_series(c,ids,now,minutes):
 start=now-minutes*60
 by_ts={}
 # Query each indexed sensor independently, then coalesce onto minute timestamps.
 for field,sid in ids.items():
  for ts,value in c.execute('SELECT timestamp_utc,value FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<=? AND quality_flags&16777216=0 ORDER BY timestamp_utc',(sid,start,now)):
   if finite(value):by_ts.setdefault(ts,{'t':iso(ts)})[field]=value
 fields=list(ids)
 rows=[]
 for ts,row in sorted(by_ts.items()):
  # Preserve null for unavailable measurements; do not forward-fill stale data.
  for field in fields:row.setdefault(field,None)
  rows.append(row)
 return rows

def aux_values(c,now,stale):
 out={}
 tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
 if 'meteobridge_health' in tables:
  row=c.execute('SELECT * FROM meteobridge_health ORDER BY timestamp_utc DESC LIMIT 1').fetchone()
  cols=[r[1] for r in c.execute('PRAGMA table_info(meteobridge_health)')]
  if row and 0<=now-row[0]<=stale:
   d=dict(zip(cols,row))
   rename={'uptime_hours':'bridge_uptime_hours','data_age_seconds':'bridge_data_age_s','signal_min_db':'signal_min','signal_max_db':'signal_max'}
   out.update({rename.get(k,k):v for k,v in d.items() if k not in ('timestamp_utc','quality_flags') and (v is None or finite(v))})
 if 'derived_weather_observation' in tables:
  row=c.execute('SELECT * FROM derived_weather_observation ORDER BY timestamp_utc DESC LIMIT 1').fetchone()
  cols=[r[1] for r in c.execute('PRAGMA table_info(derived_weather_observation)')]
  if row and 0<=now-row[0]<=stale:
   d=dict(zip(cols,row));out.update({k:v for k,v in d.items() if k not in ('timestamp_utc','quality_flags') and (v is None or finite(v))})
 if 'weather_daily' in tables:
  day=dt.datetime.fromtimestamp(now,UTC).date().isoformat()
  row=c.execute('SELECT * FROM weather_daily WHERE day_utc=?',(day,)).fetchone()
  cols=[r[1] for r in c.execute('PRAGMA table_info(weather_daily)')]
  if row:
   d=dict(zip(cols,row));out.update({k:v for k,v in d.items() if k not in ('day_utc','updated_at_utc','quality_flags') and (v is None or finite(v))})
 return out

def series_data(c, catalogue, now, hours=24, interval=300):
    start = now - hours * 3600
    first_bucket = (start // interval) * interval
    last_bucket = (now // interval) * interval

    fields = {
        'temperature_c': (0, 'th0temp'),
        'indoor_temperature_c': (0, 'thb0temp'),
        'humidity_percent': (0, 'th0hum'),
        'pressure_hpa': (0, 'thb0seapress'),
        'wind_speed_mph': (0, 'wind0avgwind'),
        'wind_gust_mph': (0, 'wind0wind'),
        'wind_direction_deg': (0, 'wind0dir'),
        'rain_rate_mm_h': (0, 'rain0rate'),
        'solar_radiation_wm2': (0, 'sol0rad'),
        'uv_index': (0, 'uv0index'),
        'ground_temperature_c': (0, 't3temp'),
        'soil_temperature_c': (0, 'th10temp'),
        'soil_wetness_cbar': (0, 'th10hum'),
        'greenhouse_temperature_c': (0, 'th11temp'),
    }

    result = []

    for bucket in range(first_bucket, last_bucket + 1, interval):
        end = min(bucket + interval - 1, now)

        sample = {'t': iso(end)}

        for field, sensor_key in fields.items():
            sensor_id = catalogue.get(sensor_key)

            if sensor_id is None:
                sample[field] = None
                continue

            row = c.execute(
                '''
                SELECT value
                FROM sensor_observation
                WHERE sensor_id=?
                  AND timestamp_utc>=?
                  AND timestamp_utc<=?
                  AND value IS NOT NULL
                  AND quality_flags&16777216=0
                ORDER BY timestamp_utc DESC
                LIMIT 1
                ''',
                (sensor_id, bucket, end),
            ).fetchone()

            sample[field] = row[0] if row else None

        # Derived weather nearest the end of this bucket.
        row = c.execute(
            '''
            SELECT
                dew_point_c,
                lightning_distance
            FROM derived_weather_observation
            WHERE timestamp_utc>=?
              AND timestamp_utc<=?
            ORDER BY timestamp_utc DESC
            LIMIT 1
            ''',
            (bucket, end),
        ).fetchone()

        sample['dew_point_c'] = row[0] if row else None
        sample['lightning_distance'] = row[1] if row else None

        # Daily cumulative values for the UTC date represented by the bucket.
        day = dt.datetime.fromtimestamp(end, UTC).date().isoformat()

        row = c.execute(
            '''
            SELECT
                rain_today_mm,
                lightning_strikes_today
            FROM weather_daily
            WHERE day_utc=?
            ''',
            (day,),
        ).fetchone()

        sample['rain_today_mm'] = row[0] if row else None
        sample['lightning_strikes_today'] = row[1] if row else None

        # PRO2 health nearest the end of this bucket.
        row = c.execute(
            '''
            SELECT
                cpu_load_percent,
                uptime_hours,
                storage_usage_percent,
                ram_usage_percent,
                power_consumption_w,
                process_count,
                data_age_seconds,
                voltage_v,
                current_a,
                signal_min_db,
                signal_max_db,
                base_board_temperature_c,
                rf_board_temperature_c
            FROM meteobridge_health
            WHERE timestamp_utc>=?
              AND timestamp_utc<=?
            ORDER BY timestamp_utc DESC
            LIMIT 1
            ''',
            (bucket, end),
        ).fetchone()

        health_names = (
            'cpu_load_percent',
            'bridge_uptime_hours',
            'storage_usage_percent',
            'ram_usage_percent',
            'power_consumption_w',
            'process_count',
            'bridge_data_age_s',
            'voltage_v',
            'current_a',
            'signal_min',
            'signal_max',
            'base_board_temperature_c',
            'rf_board_temperature_c',
        )

        for i, name in enumerate(health_names):
            sample[name] = row[i] if row else None

        meaningful = (
            'temperature_c',
            'humidity_percent',
            'pressure_hpa',
            'indoor_temperature_c',
            'ground_temperature_c',
            'soil_temperature_c',
        )

        if not any(sample.get(k) is not None for k in meaningful):
            continue

        result.append(sample)

    return result

def daily_log_data(
    c,
    catalogue,
    now,
    legacy_path=Path('/mnt/weathercam/logs/daily-log-cutover-snapshot.json'),
    retention_days=366,
    legacy_cutoff='2026-12-01',
):
    """
    Build weather_station_daily_log.json from SQLite.

    During migration, existing historical day records are preserved and
    SQLite-calculated fields are overlaid. Rainfall is taken only from
    weather_daily.rain_today_mm. It is never inferred from rain rate.
    """

    # Preserve the existing historical daily records during migration.
    days = {}
    legacy_days = {}

    try:
        legacy = json.loads(legacy_path.read_text(encoding='utf-8'))

        if isinstance(legacy, dict):
            existing = legacy.get('days', {})

            if isinstance(existing, dict):
                for day, values in existing.items():
                    if isinstance(day, str) and isinstance(values, dict):
                        days[day] = dict(values)
                        legacy_days[day] = dict(values)

    except (OSError, ValueError, TypeError):
        pass

    today = dt.datetime.fromtimestamp(now, UTC).date()
    first_day = today - dt.timedelta(days=retention_days - 1)
    first_epoch = int(
        dt.datetime.combine(
            first_day,
            dt.time.min,
            tzinfo=UTC,
        ).timestamp()
    )

    def day_bucket(timestamp):
        return dt.datetime.fromtimestamp(
            timestamp,
            UTC,
        ).date().isoformat()

    def sensor_daily(sensor_key):
        """
        Return:
            {
                YYYY-MM-DD: {
                    count,
                    average,
                    minimum,
                    maximum,
                    latest,
                    latest_timestamp
                }
            }
        """

        sensor_id = catalogue.get(sensor_key)

        if sensor_id is None:
            return {}

        result = {}

        rows = c.execute(
            '''
            SELECT
                timestamp_utc,
                value
            FROM sensor_observation
            WHERE sensor_id=?
              AND timestamp_utc>=?
              AND timestamp_utc<=?
              AND value IS NOT NULL
            ORDER BY timestamp_utc
            ''',
            (
                sensor_id,
                first_epoch,
                now,
            ),
        )

        for timestamp_utc, value in rows:
            if not finite(value):
                continue

            day = day_bucket(timestamp_utc)

            item = result.setdefault(
                day,
                {
                    'count': 0,
                    'total': 0.0,
                    'minimum': value,
                    'maximum': value,
                    'latest': value,
                    'latest_timestamp': timestamp_utc,
                },
            )

            item['count'] += 1
            item['total'] += value
            item['minimum'] = min(item['minimum'], value)
            item['maximum'] = max(item['maximum'], value)

            if timestamp_utc >= item['latest_timestamp']:
                item['latest'] = value
                item['latest_timestamp'] = timestamp_utc

        for item in result.values():
            item['average'] = (
                item['total'] / item['count']
                if item['count']
                else None
            )

        return result

    def overlay_min_max(sensor_key, min_field=None, max_field=None):
        for day, item in sensor_daily(sensor_key).items():
            record = days.setdefault(day, {})

            if min_field:
                record[min_field] = item['minimum']

            if max_field:
                record[max_field] = item['maximum']

    def overlay_average(sensor_key, average_field, count_field):
        for day, item in sensor_daily(sensor_key).items():
            record = days.setdefault(day, {})

            record[average_field] = item['average']
            record[count_field] = item['count']

    # Physical weather extrema.
    overlay_min_max(
        (0, 'th0temp'),
        min_field='temp_min_c',
        max_field='temp_max_c',
    )

    overlay_min_max(
        (0, 'thb0seapress'),
        min_field='pressure_min_hpa',
        max_field='pressure_max_hpa',
    )

    overlay_min_max(
        (0, 'rain0rate'),
        max_field='rain_max_mm_h',
    )

    overlay_min_max(
        (0, 'wind0wind'),
        max_field='wind_gust_mph',
    )

    overlay_min_max(
        (0, 'th0hum'),
        min_field='humidity_min',
        max_field='humidity_max',
    )

    overlay_min_max(
        (0, 'sol0rad'),
        max_field='solar_max_wm2',
    )

    overlay_min_max(
        (0, 'uv0index'),
        max_field='uv_max',
    )

    # Physical weather averages and counts.
    overlay_average(
        (0, 'thb0temp'),
        'indoor_temp_avg_c',
        'indoor_temp_avg_c_count',
    )

    overlay_average(
        (0, 't3temp'),
        'ground_temp_avg_c',
        'ground_temp_avg_c_count',
    )

    overlay_average(
        (0, 'th10hum'),
        'soil_wetness_avg_cbar',
        'soil_wetness_avg_cbar_count',
    )

    overlay_average(
        (0, 'th10temp'),
        'soil_temp_avg_c',
        'soil_temp_avg_c_count',
    )

    overlay_average(
        (0, 'th11temp'),
        'greenhouse_temp_avg_c',
        'greenhouse_temp_avg_c_count',
    )

    tables = {
        row[0]
        for row in c.execute(
            '''
            SELECT name
            FROM sqlite_master
            WHERE type='table'
            '''
        )
    }

    # Derived weather extrema. These fields are present only for periods
    # collected after derived-weather SQLite ingestion was enabled.
    if 'derived_weather_observation' in tables:
        rows = c.execute(
            '''
            SELECT
                timestamp_utc,
                dew_point_c,
                heat_index_c,
                wind_chill_c
            FROM derived_weather_observation
            WHERE timestamp_utc>=?
              AND timestamp_utc<=?
            ORDER BY timestamp_utc
            ''',
            (
                first_epoch,
                now,
            ),
        )

        for (
            timestamp_utc,
            dew_point_c,
            heat_index_c,
            wind_chill_c,
        ) in rows:
            day = day_bucket(timestamp_utc)
            record = days.setdefault(day, {})

            if finite(dew_point_c):
                if (
                    'dew_min_c' not in record
                    or dew_point_c < record['dew_min_c']
                ):
                    record['dew_min_c'] = dew_point_c

                if (
                    'dew_max_c' not in record
                    or dew_point_c > record['dew_max_c']
                ):
                    record['dew_max_c'] = dew_point_c

            if finite(heat_index_c):
                if (
                    'heat_index_max_c' not in record
                    or heat_index_c > record['heat_index_max_c']
                ):
                    record['heat_index_max_c'] = heat_index_c

            if finite(wind_chill_c):
                if (
                    'wind_chill_min_c' not in record
                    or wind_chill_c < record['wind_chill_min_c']
                ):
                    record['wind_chill_min_c'] = wind_chill_c

    # PRO2 health averages, counts, latest uptime and signal extrema.
    if 'meteobridge_health' in tables:
        health_fields = (
            (
                'cpu_load_percent',
                'cpu_load_avg',
                'cpu_load_avg_count',
            ),
            (
                'storage_usage_percent',
                'storage_usage_avg',
                'storage_usage_avg_count',
            ),
            (
                'ram_usage_percent',
                'ram_usage_avg',
                'ram_usage_avg_count',
            ),
            (
                'power_consumption_w',
                'power_consumption_avg',
                'power_consumption_avg_count',
            ),
            (
                'process_count',
                'process_count_avg',
                'process_count_avg_count',
            ),
            (
                'data_age_seconds',
                'data_age_avg',
                'data_age_avg_count',
            ),
            (
                'voltage_v',
                'voltage_avg',
                'voltage_avg_count',
            ),
            (
                'current_a',
                'current_avg',
                'current_avg_count',
            ),
            (
                'base_board_temperature_c',
                'base_board_temp_avg_c',
                'base_board_temp_avg_c_count',
            ),
            (
                'rf_board_temperature_c',
                'rf_board_temp_avg_c',
                'rf_board_temp_avg_c_count',
            ),
        )

        health_rows = list(
            c.execute(
                '''
                SELECT
                    timestamp_utc,
                    cpu_load_percent,
                    uptime_hours,
                    storage_usage_percent,
                    ram_usage_percent,
                    power_consumption_w,
                    voltage_v,
                    current_a,
                    process_count,
                    data_age_seconds,
                    signal_min_db,
                    signal_max_db,
                    base_board_temperature_c,
                    rf_board_temperature_c
                FROM meteobridge_health
                WHERE timestamp_utc>=?
                  AND timestamp_utc<=?
                ORDER BY timestamp_utc
                ''',
                (
                    first_epoch,
                    now,
                ),
            )
        )

        column_names = (
            'timestamp_utc',
            'cpu_load_percent',
            'uptime_hours',
            'storage_usage_percent',
            'ram_usage_percent',
            'power_consumption_w',
            'voltage_v',
            'current_a',
            'process_count',
            'data_age_seconds',
            'signal_min_db',
            'signal_max_db',
            'base_board_temperature_c',
            'rf_board_temperature_c',
        )

        by_day = {}

        for row in health_rows:
            item = dict(zip(column_names, row))
            day = day_bucket(item['timestamp_utc'])

            state = by_day.setdefault(
                day,
                {
                    'values': {
                        sqlite_field: []
                        for sqlite_field, _, _ in health_fields
                    },
                    'uptime_last': None,
                    'uptime_timestamp': None,
                    'signal_min': None,
                    'signal_max': None,
                },
            )

            for sqlite_field, _, _ in health_fields:
                value = item.get(sqlite_field)

                if finite(value):
                    state['values'][sqlite_field].append(value)

            uptime = item.get('uptime_hours')

            if finite(uptime):
                if (
                    state['uptime_timestamp'] is None
                    or item['timestamp_utc']
                    >= state['uptime_timestamp']
                ):
                    state['uptime_last'] = uptime
                    state['uptime_timestamp'] = item['timestamp_utc']

            signal_min = item.get('signal_min_db')

            if finite(signal_min):
                if (
                    state['signal_min'] is None
                    or signal_min < state['signal_min']
                ):
                    state['signal_min'] = signal_min

            signal_max = item.get('signal_max_db')

            if finite(signal_max):
                if (
                    state['signal_max'] is None
                    or signal_max > state['signal_max']
                ):
                    state['signal_max'] = signal_max

        for day, state in by_day.items():
            record = days.setdefault(day, {})

            for (
                sqlite_field,
                average_field,
                count_field,
            ) in health_fields:
                values = state['values'][sqlite_field]

                if values:
                    record[average_field] = (
                        sum(values) / len(values)
                    )
                    record[count_field] = len(values)

            if state['uptime_last'] is not None:
                record['uptime_last'] = state['uptime_last']

            if state['signal_min'] is not None:
                record['signal_min'] = state['signal_min']

            if state['signal_max'] is not None:
                record['signal_max'] = state['signal_max']

    # Daily cumulative values. Rainfall comes only from the verified
    # daily Meteobridge accumulation, never from rain-rate integration.
    if 'weather_daily' in tables:
        rows = c.execute(
            '''
            SELECT
                day_utc,
                rain_today_mm,
                wind_gust_max_today_mph,
                sunshine_hours_today
            FROM weather_daily
            WHERE day_utc>=?
              AND day_utc<=?
            ORDER BY day_utc
            ''',
            (
                first_day.isoformat(),
                today.isoformat(),
            ),
        )

        for (
            day,
            rain_today_mm,
            wind_gust_max_today_mph,
            sunshine_hours_today,
        ) in rows:
            record = days.setdefault(day, {})

            if finite(rain_today_mm):
                record['rain_mm'] = rain_today_mm

            if finite(wind_gust_max_today_mph):
                record['wind_gust_mph'] = (
                    wind_gust_max_today_mph
                )

            if finite(sunshine_hours_today):
                record['sunshine_hours'] = (
                    sunshine_hours_today
                )

    # Keep only the configured retention window and ensure stable order.

    retained = {
    day: days[day]
    for day in sorted(days)
    if first_day.isoformat() <= day <= today.isoformat()
    }

    # Records through the migration cutoff came from the established legacy
    # daily pipeline and may contain more complete coverage than the migrated
    # SQLite data. Preserve those records exactly. SQLite becomes authoritative
    # for dates after the cutoff.
    for day, values in legacy_days.items():
        if (
            first_day.isoformat() <= day <= legacy_cutoff
            and day <= today.isoformat()
        ):
            retained[day] = dict(values)

    # Enrich completed compatibility records with canonical daily_summary
    # values. Keep auxiliary PRO2, signal, soil and greenhouse fields from
    # the richer compatibility record.
    #
    # Extrema are replaced only where the primary Davis temperature series
    # is at least 95% complete. This avoids replacing a better-covered
    # compatibility extreme with one calculated from a partial day.
    summary_always_mapping = {
        'temperature_mean': 'temp_avg_c',
        'humidity_mean': 'humidity_avg',
        'dew_point_mean': 'dew_avg_c',
        'pressure_mean': 'pressure_avg_hpa',
        'completeness_pct': 'completeness_pct',
        'quality_flags': 'quality_flags',
    }

    summary_complete_mapping = {
        'temperature_min': 'temp_min_c',
        'temperature_max': 'temp_max_c',
        'pressure_min': 'pressure_min_hpa',
        'pressure_max': 'pressure_max_hpa',
        'solar_max_wm2': 'solar_max_wm2',
        'uv_max': 'uv_max',
    }

    summary_rows = c.execute(
        '''
        SELECT
            day,
            temperature_min,
            temperature_max,
            temperature_mean,
            humidity_mean,
            dew_point_mean,
            pressure_min,
            pressure_max,
            pressure_mean,
            rain_mm,
            solar_max_wm2,
            uv_max,
            completeness_pct,
            quality_flags
        FROM daily_summary
        WHERE day>=?
          AND day<?
        ORDER BY day
        ''',
        (
            first_day.isoformat(),
            today.isoformat(),
        ),
    )

    summary_columns = (
        'day',
        'temperature_min',
        'temperature_max',
        'temperature_mean',
        'humidity_mean',
        'dew_point_mean',
        'pressure_min',
        'pressure_max',
        'pressure_mean',
        'rain_mm',
        'solar_max_wm2',
        'uv_max',
        'completeness_pct',
        'quality_flags',
    )

    for summary_row in summary_rows:
        summary = dict(zip(summary_columns, summary_row))
        day = summary['day']

        # daily_summary does not create new compatibility-only days here.
        # It enriches days already represented in the retained daily log.
        record = retained.get(day)

        if not isinstance(record, dict):
            continue

        for source, target in summary_always_mapping.items():
            value = summary.get(source)

            if value is not None:
                record[target] = value

        completeness = summary.get('completeness_pct')

        if (
            finite(completeness)
            and completeness >= 95.0
        ):
            for source, target in summary_complete_mapping.items():
                value = summary.get(source)

                if value is not None:
                    record[target] = value

        # Only a finalised, authoritative weather_daily value is stored in
        # daily_summary.rain_mm. Never infer daily rainfall from rain rate.
        rain_mm = summary.get('rain_mm')

        if finite(rain_mm):
            record['rain_mm'] = rain_mm

    retained = {
        day: retained[day]
        for day in sorted(retained)
    }

    return {'days': retained}


def history_data(c, daily_log, now, history_days=30):
    """
    Build weather_station_history.json from SQLite-derived data.

    The daily section contains the most recent completed days from the
    canonical daily log. Year-to-date records come directly from validated
    Davis observations in sensor_observation.
    """

    today = dt.datetime.fromtimestamp(now, UTC).date()
    current_year = today.year

    days = daily_log.get('days', {}) if isinstance(daily_log, dict) else {}
    completed_days = []

    # daily_summary is authoritative for completed-day canonical weather
    # statistics. The daily log remains the compatibility source for richer
    # auxiliary history such as CPU, signal, soil, greenhouse and PRO2 data.
    #
    # Core extrema are replaced only when the primary Davis temperature
    # series is at least 95% complete. This avoids replacing a more complete
    # compatibility extreme with an extreme calculated from a partial day.
    always_mapping = {
        'temperature_mean': 'temp_avg_c',
        'humidity_mean': 'humidity_avg',
        'dew_point_mean': 'dew_avg_c',
        'pressure_mean': 'pressure_avg_hpa',
        'completeness_pct': 'completeness_pct',
        'quality_flags': 'quality_flags',
    }

    complete_mapping = {
        'temperature_min': 'temp_min_c',
        'temperature_max': 'temp_max_c',
        'pressure_min': 'pressure_min_hpa',
        'pressure_max': 'pressure_max_hpa',
        'solar_max_wm2': 'solar_max_wm2',
        'uv_max': 'uv_max',
    }

    if isinstance(days, dict):
        for day in sorted(days):
            if day >= today.isoformat():
                continue

            values = days.get(day)

            if not isinstance(values, dict):
                continue

            merged = dict(values)

            summary = c.execute(
                '''
                SELECT
                    temperature_min,
                    temperature_max,
                    temperature_mean,
                    humidity_mean,
                    dew_point_mean,
                    pressure_min,
                    pressure_max,
                    pressure_mean,
                    rain_mm,
                    solar_max_wm2,
                    uv_max,
                    completeness_pct,
                    quality_flags
                FROM daily_summary
                WHERE day=?
                ''',
                (day,),
            ).fetchone()

            if summary:
                columns = (
                    'temperature_min',
                    'temperature_max',
                    'temperature_mean',
                    'humidity_mean',
                    'dew_point_mean',
                    'pressure_min',
                    'pressure_max',
                    'pressure_mean',
                    'rain_mm',
                    'solar_max_wm2',
                    'uv_max',
                    'completeness_pct',
                    'quality_flags',
                )

                summary = dict(zip(columns, summary))

                for source, target in always_mapping.items():
                    value = summary.get(source)

                    if value is not None:
                        merged[target] = value

                completeness = summary.get(
                    'completeness_pct'
                )

                if (
                    finite(completeness)
                    and completeness >= 95.0
                ):
                    for source, target in complete_mapping.items():
                        value = summary.get(source)

                        if value is not None:
                            merged[target] = value

                # Rain only overrides compatibility history when the nightly
                # finaliser has an authoritative weather_daily value.
                rain_mm = summary.get('rain_mm')

                if finite(rain_mm):
                    merged['rain_mm'] = rain_mm

            completed_days.append({
                'date': day,
                **merged,
            })

    completed_days = completed_days[-history_days:]

    year_start = int(
        dt.datetime(
            current_year,
            1,
            1,
            tzinfo=UTC,
        ).timestamp()
    )

    next_year_start = int(
        dt.datetime(
            current_year + 1,
            1,
            1,
            tzinfo=UTC,
        ).timestamp()
    )

    def record(code, lower, upper, descending):
        direction = 'DESC' if descending else 'ASC'

        row = c.execute(
            f'''
            SELECT
                so.value,
                so.timestamp_utc
            FROM sensor_observation so
            JOIN sensor s
              ON s.id=so.sensor_id
            WHERE s.station_id=0
              AND s.code=?
              AND so.timestamp_utc>=?
              AND so.timestamp_utc<?
              AND so.value BETWEEN ? AND ?
            ORDER BY
                so.value {direction},
                so.timestamp_utc ASC
            LIMIT 1
            ''',
            (
                code,
                year_start,
                next_year_start,
                lower,
                upper,
            ),
        ).fetchone()

        if not row:
            return None

        value, timestamp_utc = row

        if not finite(value):
            return None

        return {
            'value': round(value, 1),
            'when': iso(timestamp_utc),
        }

    record_specs = (
        ('temp_max_c', 'th0temp', -40.0, 60.0, True),
        ('temp_min_c', 'th0temp', -40.0, 60.0, False),
        ('pressure_max_hpa', 'thb0seapress', 850.0, 1100.0, True),
        ('pressure_min_hpa', 'thb0seapress', 850.0, 1100.0, False),
    )

    year_records = {}

    for name, code, lower, upper, descending in record_specs:
        value = record(
            code,
            lower,
            upper,
            descending,
        )

        if value is not None:
            year_records[name] = value

    result = {
        'source': 'sqlite-v3',
        'updated': iso(now),
    }

    if completed_days:
        result['daily'] = completed_days

    if year_records:
        result['year_records'] = year_records

    return result


def one_hour_changes(c, catalogue, now):
    result = {
        'temp_change_1h_c': None,
        'humidity_change_1h': None,
        'pressure_change_1h_hpa': None,
    }

    measurements = {
        'temp_change_1h_c': (0, 'th0temp'),
        'humidity_change_1h': (0, 'th0hum'),
        'pressure_change_1h_hpa': (0, 'thb0seapress'),
    }

    target = now - 3600

    for field, sensor_key in measurements.items():
        sensor_id = catalogue.get(sensor_key)
        if sensor_id is None:
            continue

        current = c.execute(
            '''
            SELECT timestamp_utc, value
            FROM sensor_observation
            WHERE sensor_id=?
              AND value IS NOT NULL
            ORDER BY timestamp_utc DESC
            LIMIT 1
            ''',
            (sensor_id,),
        ).fetchone()

        previous = c.execute(
            '''
            SELECT timestamp_utc, value
            FROM sensor_observation
            WHERE sensor_id=?
              AND value IS NOT NULL
              AND timestamp_utc <= ?
            ORDER BY timestamp_utc DESC
            LIMIT 1
            ''',
            (sensor_id, target),
        ).fetchone()

        if not current or not previous:
            continue

        # Current observation must still represent live conditions.
        if now - current[0] > 300:
            continue

        # Don't compare against an observation wildly older than one hour.
        if target - previous[0] > 600:
            continue

        result[field] = round(current[1] - previous[1], 2)

    return result

# Use rate-based estimates consistently while measured minute totals are not available for all stations.
COMPARE_RAIN_CODES=('rain0rate','rain1!1rate','rain2!0rate')
# Same quantity from each station: field -> (aggregate, codes for stations 0,1,2).
COMPARE_FIELDS={
 'temperature_c':('AVG',('th0temp','th1!0temp','th2!0temp')),
 'humidity_percent':('AVG',('th0hum','th1!0hum','th2!0hum')),
 'pressure_hpa':('AVG',('thb0seapress','thb1!0seapress','thb2!0seapress')),
 'wind_speed_mph':('AVG',('wind0avgwind','wind1avgwind','wind2!0avgwind')),
 'wind_gust_mph':('MAX',('wind0wind','wind1wind','wind2!0wind')),
 'wind_direction_deg':('CIRCULAR',('wind0dir','wind1dir','wind2!0dir')),
 'rain_rate_mm_h':('MAX',COMPARE_RAIN_CODES),
 'solar_radiation_wm2':('AVG',('sol0rad','sol1!0rad','sol2!0rad')),
 'uv_index':('AVG',('uv0index','uv1!0index','uv2!0index')),
 'rain_mm':('RAIN',COMPARE_RAIN_CODES),
}
COMPARE_PERIODS={'24h':(24*3600,300),'7d':(7*24*3600,3600)}
def compare_wind_directions(c,sid,first,now,step):
 rows=c.execute('''SELECT (timestamp_utc/?)*?,value FROM sensor_observation
  WHERE sensor_id=? AND timestamp_utc BETWEEN ? AND ? AND value BETWEEN 0 AND 360
  ORDER BY timestamp_utc''',(step,step,sid,first,now))
 for bucket,samples in groupby(rows,key=lambda row:row[0]):
  angles=[math.radians(v) for _,v in samples]
  x=sum(map(math.cos,angles));y=sum(map(math.sin,angles))
  if math.hypot(x,y)>1e-9*len(angles):
   yield bucket,round(math.degrees(math.atan2(y,x))%360,2)%360

def compare_dew_point(temp,humidity):
 if not finite(temp) or not finite(humidity) or not -60<=temp<=60 or not 0<humidity<=100:return None
 # Same Magnus formula as the daily summary, applied to this comparison bucket's means.
 gamma=math.log(humidity/100)+17.625*temp/(243.04+temp)
 return round(243.04*gamma/(17.625-gamma),2)

def compare_data(c,catalogue,now):
 """Per-station series on a shared time axis, so stations can be overlaid on one graph."""
 periods={}
 for name,(span,step) in COMPARE_PERIODS.items():
  first=((now-span)//step)*step;last=(now//step)*step
  times=list(range(first,last+1,step))
  out={'t':[iso(t+step-1 if t+step-1<=now else now) for t in times]}
  for field,(agg,codes) in COMPARE_FIELDS.items():
   for st,code in enumerate(codes):
    values=[None]*len(times);sid=catalogue.get((st,code))
    if sid is not None:
     rows=compare_wind_directions(c,sid,first,now,step) if agg=='CIRCULAR' else c.execute(
      'SELECT (timestamp_utc/?)*?,%s FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<=? AND value IS NOT NULL GROUP BY 1'%(('AVG(value)*%d/3600.0'%step) if agg=='RAIN' else agg+'(value)'),(step,step,sid,first,now))
     for bucket,value in rows:
      i=(bucket-first)//step
      if 0<=i<len(values) and finite(value):values[i]=round(value,2)
    out['%s_%d'%(field,st)]=values
  for st in STATION_NAMES:
   out[f'dew_point_c_{st}']=[compare_dew_point(t,h) for t,h in zip(out[f'temperature_c_{st}'],out[f'humidity_percent_{st}'])]
  periods[name]=out
 return {'source':'sqlite-v3','updated':iso(now),'stations':[{'station_id':k,'name':v} for k,v in STATION_NAMES.items()],'periods':periods}

DAILY_HISTORY_COLUMNS=(
 ('temperature_min','temp_min_c'),('temperature_max','temp_max_c'),('temperature_mean','temp_avg_c'),
 ('humidity_mean','humidity_avg'),('dew_point_mean','dew_avg_c'),
 ('pressure_min','pressure_min_hpa'),('pressure_max','pressure_max_hpa'),('pressure_mean','pressure_avg_hpa'),
 ('rain_mm','rain_mm'),('wind_gust_max_mph','wind_gust_mph'),('solar_max_wm2','solar_max_wm2'),('uv_max','uv_max'),
 ('ground_temperature_mean','ground_temp_avg_c'),
)
def daily_history_data(c,now):
 """Every completed day in daily_summary (all years), keyed by date, for 'on this date' and long-term statistics."""
 today=dt.datetime.fromtimestamp(now,UTC).date().isoformat()
 names=[c_ for c_,_ in DAILY_HISTORY_COLUMNS]
 days={}
 for row in c.execute('SELECT day,%s FROM daily_summary WHERE day<? ORDER BY day'%','.join(names),(today,)):
  record={out:round(v,2) for (_,out),v in zip(DAILY_HISTORY_COLUMNS,row[1:]) if finite(v)}
  if record:days[str(row[0])[:10]]=record
 return {'source':'sqlite-v3','updated':iso(now),'days':days}

def data_quality_data(c,now):
 """Per-month completeness of every completed day in daily_summary (all years), for the health Data quality page."""
 today=dt.datetime.fromtimestamp(now,UTC).date().isoformat()
 months={}
 for day,comp,obs,exp,rain in c.execute('SELECT day,completeness_pct,observation_count,expected_observation_count,rain_mm FROM daily_summary WHERE day<? ORDER BY day',(today,)):
  m=months.setdefault(str(day)[:7],{'month':str(day)[:7],'days':0,'_comp':0.0,'comp_days':0,'below_90':0,'below_50':0,'rain_missing_days':0,'observations':0,'expected':0,'rain_mm':0.0})
  m['days']+=1
  if finite(comp):
   m['_comp']+=comp;m['comp_days']+=1;m['below_90']+=comp<90;m['below_50']+=comp<50
  if finite(obs):m['observations']+=int(obs)
  if finite(exp):m['expected']+=int(exp)
  if finite(rain):m['rain_mm']+=rain
  else:m['rain_missing_days']+=1
 out=[]
 for m in months.values():
  n=m.pop('comp_days');total=m.pop('_comp')
  m['completeness_pct']=round(total/n,1) if n else None
  m['rain_mm']=round(m['rain_mm'],1)
  out.append(m)
 return {'source':'sqlite-v3','updated':iso(now),'months':out}

LINK_DAYS=14
LINK_SENSORS=('th10temp','th11temp','sol0rad')  # the Davis outdoor sensors that share the ISS radio link

def link_quality_data(c,now):
 """Davis ISS radio signal per UTC day beside the minute coverage of the sensors that use that link.

 The signal is the receiver's own reading (one value for the whole link), so it explains weak
 coverage on those sensors but says nothing about wired or other-station sensors.
 """
 start=(now//86400-LINK_DAYS+1)*86400
 days={}
 try:
  for ts,lo,hi in c.execute('SELECT timestamp_utc,signal_min_db,signal_max_db FROM meteobridge_health WHERE timestamp_utc>=? AND timestamp_utc<?',(start,now)):
   if not(finite(lo) and finite(hi)):continue
   d=days.setdefault(ts//86400*86400,{'n':0,'sum':0.0,'worst':hi})
   d['n']+=1;d['sum']+=(lo+hi)/2;d['worst']=min(d['worst'],lo)
 except sqlite3.Error:
  return None
 if not days:return None
 ids={code:sid for sid,code in c.execute('SELECT id,code FROM sensor WHERE station_id=0 AND code IN (%s)'%','.join('?'*len(LINK_SENSORS)),LINK_SENSORS)}
 cover={}
 for code,sid in ids.items():
  for day,n in c.execute('SELECT timestamp_utc/86400*86400,COUNT(*) FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<? GROUP BY 1',(sid,start,now)):
   cover.setdefault(day,[]).append(n)
 out=[]
 for day in sorted(days):
  d=days[day];counts=cover.get(day,[]);full_day=day+86400<=now
  out.append({'day':dt.datetime.fromtimestamp(day,UTC).date().isoformat(),'signal_avg_db':round(d['sum']/d['n'],1),'signal_worst_db':round(d['worst'],1),
              'sensor_coverage_pct':round(sum(counts)/(len(ids)*(1440 if full_day else max(1,(now-day)//60)))*100,1) if counts else None})
 return {'sensors':list(LINK_SENSORS),'days':out}

QUALITY_STATIONS={0:'Davis VP2 Plus',1:'Ecowitt',2:'Tempest'}
QUALITY_MIN_ROWS=360  # a month needs six hours of rows to count as the start of a sensor's minute record (a few stray old rows do not)
QUALITY_REFRESH_SECONDS=6*3600
QUALITY_RECOMPUTE_MONTHS=3

def quality_kind(code):
 """Lightning is event-driven and rain totals are counters, so neither can be judged by minute coverage."""
 if code.startswith('lgt'):return 'event'
 if code.startswith('rain') and code.endswith('total'):return 'counter'
 return 'continuous'

def quality_cadence(code):
 """The console updates pressure about six minutes in seven, so one missing minute there is normal."""
 return 6/7 if code.startswith('thb') and code.endswith('press') else 1.0

def month_start_ts(y,m):return int(dt.datetime(y,m,1,tzinfo=UTC).timestamp())
def next_month(y,m):return (y+1,1) if m==12 else (y,m+1)

def station_quality_data(c,now,previous=None,full=False):
 """Per-station, per-sensor minute completeness. Each sensor is scored only from when its minute record began
 (the first month with a day of rows) until now, or until its last row if the channel is inactive."""
 cur=dt.datetime.fromtimestamp(now,UTC)
 prev={}
 if not full and isinstance(previous,dict) and previous.get('version')==3:
  prev={s_['id']:s_ for s_ in previous.get('stations',[]) if isinstance(s_,dict)}
 y,m=cur.year,cur.month
 for _ in range(QUALITY_RECOMPUTE_MONTHS-1):y,m=(y-1,12) if m==1 else (y,m-1)
 cutoff=month_start_ts(y,m) if prev else 0
 cutoff_month=f'{y:04d}-{m:02d}'
 sensors=c.execute('SELECT id,station_id,code,measurement,is_active FROM sensor ORDER BY station_id,id').fetchall()
 counts={}
 ids=[r[0] for r in sensors if quality_kind(r[2])!='counter']
 archive=getattr(c,'has_archive',False)
 sources=['main'] if not archive else ['main','archive']
 for src in sources:
  # The archive is complete history that never changes, so only a full recompute reads it.
  if src=='archive' and cutoff:continue
  sql="SELECT sensor_id,strftime('%Y-%m',timestamp_utc,'unixepoch'),COUNT(*) FROM "+src+".sensor_observation WHERE timestamp_utc>=? AND sensor_id IN ("+','.join('?'*len(ids))+") GROUP BY 1,2"
  for sid,mon,n in c.execute(sql,(cutoff,*ids)):
   counts[(sid,mon)]=counts.get((sid,mon),0)+n
 stations=[]
 for stn in sorted({r[1] for r in sensors}):
  old=prev.get(stn,{});old_sensors={x['code']:x for x in old.get('sensors',[])}
  info=[]
  for sid,st,code,meas,active in sensors:
   if st!=stn:continue
   kind=quality_kind(code);rec={'id':sid,'code':code,'measurement':meas,'kind':kind if active else 'inactive'}
   if kind=='continuous' and active:
    start=old_sensors.get(code,{}).get('start')
    if start is None:
     first=sorted(mo for (s_,mo),n in counts.items() if s_==sid and n>=QUALITY_MIN_ROWS)
     if first:
      yy,mm=int(first[0][:4]),int(first[0][5:])
      starts_found=[c.execute('SELECT MIN(timestamp_utc) FROM '+src+'.sensor_observation WHERE sensor_id=? AND timestamp_utc>=?',(sid,month_start_ts(yy,mm))).fetchone()[0] for src in sources]
      start=min(t for t in starts_found if t is not None)
    rec['start']=start
    last=c.execute('SELECT MAX(timestamp_utc) FROM sensor_observation WHERE sensor_id=?',(sid,)).fetchone()[0]
    rec['last_seen']=last
   elif kind=='event' and active:
    rec['last_seen']=c.execute('SELECT MAX(timestamp_utc) FROM sensor_observation WHERE sensor_id=?',(sid,)).fetchone()[0]
   info.append(rec)
  starts=[r['start'] for r in info if r.get('start')]
  if not starts:continue
  y0,m0=dt.datetime.fromtimestamp(min(starts),UTC).year,dt.datetime.fromtimestamp(min(starts),UTC).month
  old_months={x['month']:x for x in old.get('months',[])}
  months=[]
  yy,mm=y0,m0
  while (yy,mm)<=(cur.year,cur.month):
   key=f'{yy:04d}-{mm:02d}';ms=month_start_ts(yy,mm);ny,nm=next_month(yy,mm);me=min(month_start_ts(ny,nm),now)
   if key<cutoff_month and key in old_months:
    months.append(old_months[key])
   else:
    per={};events={}
    for r in info:
     if r['kind']=='continuous':
      lo=max(ms,r['start'] or me);hi=me
      expected=int(max(0,(hi-lo)//60)*quality_cadence(r['code']))
      if expected>0:per[r['code']]=[min(counts.get((r['id'],key),0),expected),expected]
     elif r['kind']=='event':
      n=counts.get((r['id'],key),0)
      if n:events[r['code']]=n
    pcts={k:100*p/e for k,(p,e) in per.items()}
    month={'month':key,'sensors':per}
    if pcts:
     month['completeness_pct']=round(sum(pcts.values())/len(pcts),1)
     worst=min(pcts,key=pcts.get);month['worst']=[worst,round(pcts[worst],1)]
    if events:month['events']=events
    months.append(month)
   yy,mm=ny,nm
  stations.append({'id':stn,'name':QUALITY_STATIONS.get(stn,'Station %s'%stn),'sensors':info,'months':months})
 return stations

# All-time Davis records with the minute they happened. A reading only counts when the samples either side agree
# to within the tolerance, so single-minute spikes and sensor faults never become records.
MINUTE_RECORDS=(
 ('hottest','th0temp','max',-30,45,'°C',3),('coldest','th0temp','min',-30,45,'°C',3),
 ('pressure_high','thb0seapress','max',900,1070,'mb',3),('pressure_low','thb0seapress','min',900,1070,'mb',3),
 ('gust','wind0wind','max',0,150,'mph',45),('wind_average','wind0avgwind','max',0,120,'mph',25),
 ('humidity_low','th0hum','min',5,100,'%',10),('solar','sol0rad','max',0,1300,'W/m²',250),('uv','uv0index','max',0,20,'index',2),
)
RECORD_VERSION='r8'
RECORD_CANDIDATES=400
NEIGHBOUR_SECONDS=15*60

def _neighbour(c,schema,sid,ts,before):
 row=c.execute('SELECT value,timestamp_utc FROM '+schema+'.sensor_observation WHERE sensor_id=? AND timestamp_utc'+('<' if before else '>')+'? ORDER BY timestamp_utc '+('DESC' if before else 'ASC')+' LIMIT 1',(sid,ts)).fetchone()
 return row[0] if row and abs(row[1]-ts)<=NEIGHBOUR_SECONDS and row[0] is not None else None

def _extreme(c,schema,code,kind,lo,hi,tol):
 sid=c.execute('SELECT id FROM '+schema+'.sensor WHERE station_id=0 AND code=?',(code,)).fetchone()
 if not sid:return None
 sid=sid[0]
 for value,ts in c.execute('SELECT value,timestamp_utc FROM '+schema+'.sensor_observation WHERE sensor_id=? AND value BETWEEN ? AND ? ORDER BY value '+('DESC' if kind=='max' else 'ASC')+', timestamp_utc LIMIT ?',(sid,lo,hi,RECORD_CANDIDATES)).fetchall():
  around=[v for v in (_neighbour(c,schema,sid,ts,True),_neighbour(c,schema,sid,ts,False)) if v is not None]
  if around and all(abs(v-value)<=tol for v in around):return value,ts
 return None

# Rainfall in a rolling window. The archive and the new daily counter are cumulative (they reset at midnight);
# the live minute sensor holds per-minute amounts. Counter jumps that fall back again are treated as faults.
RAIN_WINDOWS=(('rain_10min',600,60.0),('rain_1h',3600,120.0))
RAIN_GAP_SECONDS=900
RAIN_MAX_MINUTE=5.0

def _counter_windows(rows):
 best={k:None for k,_,_ in RAIN_WINDOWS}
 hist=[];ptr={k:0 for k,_,_ in RAIN_WINDOWS};pending=None
 def settle(item,nxt):
  ts,v,amounts=item
  if nxt is not None and nxt[0]-ts<=RAIN_GAP_SECONDS and nxt[1]<v-0.01 and nxt[1]>0.05:return
  for k,amount in amounts.items():
   if best[k] is None or amount>best[k][0]:best[k]=(round(amount,2),ts)
 for ts,v in rows:
  if v is None:continue
  if pending is not None:settle(pending,(ts,v));pending=None
  hist.append((ts,v));amounts={}
  for k,w,cap in RAIN_WINDOWS:
   i=ptr[k]
   while i+1<len(hist) and hist[i+1][0]<=ts-w:i+=1
   ptr[k]=i
   bts,bv=hist[i]
   if v>0 and bts<=ts-w and ts-w-bts<=RAIN_GAP_SECONDS:
    amount=v-bv if v>=bv else v
    if 0<amount<=cap:amounts[k]=amount
  if amounts:pending=(ts,v,amounts)
  low=min(ptr.values())
  if low>1000:
   del hist[:low-1]
   for k in ptr:ptr[k]-=low-1
 if pending is not None:settle(pending,None)
 return best

def _increment_windows(rows):
 best={k:None for k,_,_ in RAIN_WINDOWS};recent=[]
 for ts,v in rows:
  if not 0<v<=RAIN_MAX_MINUTE:continue
  recent.append((ts,v))
  for k,w,cap in RAIN_WINDOWS:
   amount=sum(x for t,x in recent if t>ts-w)
   if amount<=cap and (best[k] is None or amount>best[k][0]):best[k]=(round(amount,2),ts)
  del recent[:max(0,len(recent)-200)]
 return best

def _merge_rain(*parts):
 out={}
 for part in parts:
  for k,row in (part or {}).items():
   if row and (k not in out or row[0]>out[k][0]):out[k]=row
 return out

def rain_window_records(c,schema,archive):
 sid=c.execute('SELECT id FROM '+schema+'.sensor WHERE station_id=0 AND code=?',('rain0total',)).fetchone()
 if archive:
  if not sid:return {}
  return _counter_windows(c.execute('SELECT timestamp_utc,value FROM '+schema+'.sensor_observation WHERE sensor_id=? ORDER BY timestamp_utc',(sid[0],)))
 try:first=c.execute('SELECT MIN(timestamp_utc) FROM weather_daily_observation').fetchone()[0]
 except sqlite3.OperationalError:first=None
 counter=_counter_windows(c.execute('SELECT timestamp_utc,rain_today_mm FROM weather_daily_observation ORDER BY timestamp_utc')) if first else {}
 minute={}
 if sid:
  query='SELECT timestamp_utc,value FROM sensor_observation WHERE sensor_id=? AND value>0 AND timestamp_utc>=?'+(' AND timestamp_utc<?' if first else '')+' ORDER BY timestamp_utc'
  args=(sid[0],ARCHIVE_END_EPOCH)+((first,) if first else ())
  minute=_increment_windows(c.execute(query,args))
 return _merge_rain(counter,minute)

ARCHIVE_END_EPOCH=1672531200  # 2023-01-01 UTC: the archive owns everything before, live minute rows after

def _span(c,schema):
 return c.execute('SELECT MIN(o.timestamp_utc),MAX(o.timestamp_utc) FROM '+schema+'.sensor_observation o JOIN '+schema+'.sensor s ON s.id=o.sensor_id WHERE s.station_id=0 AND s.code=?',('th0temp',)).fetchone()

def archive_signature(c):
 for _,name,file in c.execute('PRAGMA database_list'):
  if name=='archive' and file:
   st=os.stat(file);return f'{st.st_size}:{int(st.st_mtime)}:'+RECORD_VERSION
 return None

def minute_records_data(c,now,previous=None):
 """Records from every stored Davis minute, archive included. The archive never changes, so its part is cached."""
 signature=archive_signature(c) if getattr(c,'has_archive',False) else None
 cached=previous.get('archive_part') if isinstance(previous,dict) and signature and previous.get('archive_signature')==signature else None
 archive_part=cached
 if signature and archive_part is None:
  archive_part={'span':list(_span(c,'archive'))}
  for key,code,kind,lo,hi,_,tol in MINUTE_RECORDS:
   row=_extreme(c,'archive',code,kind,lo,hi,tol)
   if row:archive_part[key]=list(row)
  for key,row in rain_window_records(c,'archive',True).items():
   if row:archive_part[key]=list(row)
 records={};first=None
 live_span=_span(c,'main')
 starts=[x for x in ((archive_part or {}).get('span',[None])[0],live_span[0]) if x]
 first=min(starts) if starts else None
 for key,code,kind,lo,hi,unit,tol in MINUTE_RECORDS:
  best=[]
  live=_extreme(c,'main',code,kind,lo,hi,tol)
  if live:best.append(tuple(live))
  if archive_part and archive_part.get(key):best.append(tuple(archive_part[key]))
  if not best:continue
  value,ts=(max if kind=='max' else min)(best,key=lambda r:(r[0],-r[1]) if kind=='max' else (r[0],r[1]))
  records[key]={'value':round(value,1),'unit':unit,'when':iso(ts)}
 live_rain=rain_window_records(c,'main',False)
 for key,_,_ in RAIN_WINDOWS:
  best=[tuple(r) for r in (live_rain.get(key),(archive_part or {}).get(key)) if r]
  if best:
   value,ts=max(best,key=lambda r:(r[0],-r[1]));records[key]={'value':round(value,1),'unit':'mm','when':iso(ts)}
 out={'source':'sqlite-v3','updated':iso(now),'since':iso(first) if first else None,'updated_epoch':now,'record_version':RECORD_VERSION,'records':records,'archive':bool(signature)}
 if signature:out['archive_signature']=signature;out['archive_part']=archive_part
 return out

GRAPH_HISTORY_FIELDS=(
 ('temperature_c',(0,'th0temp'),'avg'),('indoor_temperature_c',(0,'thb0temp'),'avg'),('humidity_percent',(0,'th0hum'),'avg'),
 ('pressure_hpa',(0,'thb0seapress'),'avg'),('wind_speed_mph',(0,'wind0avgwind'),'avg'),('wind_gust_mph',(0,'wind0wind'),'max'),
 ('rain_rate_mm_h',(0,'rain0rate'),'max'),('solar_radiation_wm2',(0,'sol0rad'),'avg'),('ground_temperature_c',(0,'t3temp'),'avg'),
 ('soil_temperature_c',(0,'th10temp'),'avg'),('soil_wetness_cbar',(0,'th10hum'),'avg'),('greenhouse_temperature_c',(0,'th11temp'),'avg'))
GRAPH_HISTORY_HEALTH=(
 ('cpu_load_percent','cpu_load_percent','avg'),('bridge_uptime_hours','uptime_hours','max'),('storage_usage_percent','storage_usage_percent','avg'),
 ('ram_usage_percent','ram_usage_percent','avg'),('power_consumption_w','power_consumption_w','avg'),('process_count','process_count','avg'),
 ('bridge_data_age_s','data_age_seconds','avg'),('voltage_v','voltage_v','avg'),('current_a','current_a','avg'),
 ('signal_min','signal_min_db','min'),('signal_max','signal_max_db','max'),('base_board_temperature_c','base_board_temperature_c','avg'),
 ('rf_board_temperature_c','rf_board_temperature_c','avg'))
GRAPH_HISTORY_FUNC={'avg':'AVG','max':'MAX','min':'MIN'}

def _bucketed(c,sql,params,step,how):  # step and how are baked into the SQL
 return {b:v for b,v in c.execute(sql,params) if finite(v)}

def graph_history_window(c,catalogue,now,start,step):
 """Fixed-width buckets straight from SQLite so graphs have no gaps from the camera scene log."""
 keys=range(start//step,now//step+1)
 out={'t':[iso(k*step+step//2) for k in keys]}
 def fill(field,data):out[field]=[round(data[k],2) if k in data else None for k in keys]
 for field,key,how in GRAPH_HISTORY_FIELDS:
  sid=catalogue.get(key)
  if sid is None:out[field]=[None]*len(keys);continue
  fn=GRAPH_HISTORY_FUNC[how]
  fill(field,_bucketed(c,f'SELECT timestamp_utc/{step},{fn}(value) FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<=? AND value IS NOT NULL GROUP BY 1',(sid,start,now),step,how))
 tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
 if 'derived_weather_observation' in tables:
  fill('dew_point_c',_bucketed(c,f'SELECT timestamp_utc/{step},AVG(dew_point_c) FROM derived_weather_observation WHERE timestamp_utc>=? AND timestamp_utc<=? GROUP BY 1',(start,now),step,'avg'))
 else:out['dew_point_c']=[None]*len(keys)
 for field,column,how in GRAPH_HISTORY_HEALTH:
  if 'meteobridge_health' in tables:
   try:fill(field,_bucketed(c,f'SELECT timestamp_utc/{step},{GRAPH_HISTORY_FUNC[how]}({column}) FROM meteobridge_health WHERE timestamp_utc>=? AND timestamp_utc<=? GROUP BY 1',(start,now),step,how));continue
   except sqlite3.Error:pass
  out[field]=[None]*len(keys)
 # Rain accumulated since UTC midnight, from minute rain, scaled to the authoritative daily total.
 rain=[None]*len(keys);sid=catalogue.get((0,'rain0total'))
 if sid is not None:
  day0=start//86400*86400
  auth={}
  if 'weather_daily' in tables:
   auth={r[0]:r[1] for r in c.execute('SELECT day_utc,rain_today_mm FROM weather_daily WHERE day_utc>=? AND day_utc<=?',(iso(day0)[:10],iso(now)[:10])) if finite(r[1])}
  rows=[(t,v) for t,v in c.execute('SELECT timestamp_utc,value FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<=? AND value IS NOT NULL ORDER BY timestamp_utc',(sid,day0,now)) if finite(v) and 0<=v<=RAIN_MAX_MINUTE]
  totals={}
  for t,v in rows:totals[t//86400]=totals.get(t//86400,0)+v
  cum={};running={}
  for t,v in rows:
   d=t//86400;running[d]=running.get(d,0)+v;cum[t]=running[d]
  if 'weather_daily_observation' in tables:
   # Minute counter kept for the last few days covers days with no per-minute increments.
   for t,v in c.execute('SELECT timestamp_utc,rain_today_mm FROM weather_daily_observation WHERE timestamp_utc>=? AND timestamp_utc<=? AND rain_today_mm IS NOT NULL ORDER BY timestamp_utc',(day0,now)):
    if finite(v) and t//86400 not in running:cum[t]=v;totals[t//86400]=max(totals.get(t//86400,0),v)
  times=sorted(cum);i=0;carry=None
  for n,k in enumerate(keys):
   end=min((k+1)*step-1,now)
   while i<len(times) and times[i]<=end:carry=(times[i]//86400,cum[times[i]]);i+=1
   d=end//86400
   if carry and carry[0]==d:
    a=auth.get(iso(d*86400)[:10]);tot=totals.get(d,0)
    rain[n]=round(carry[1]*a/tot,2) if a is not None and a>0 and tot>0 else round(carry[1],2)
   else:rain[n]=None if auth.get(iso(d*86400)[:10],0)>0 else 0.0
 out['rain_today_mm']=rain
 return out

def graph_history_data(c,catalogue,now):
 d=dt.datetime.fromtimestamp(now,UTC)
 month_start=int(d.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp())
 return {'source':'sqlite-v3','updated':iso(now),'7d':graph_history_window(c,catalogue,now,now-7*86400,3600),'month':graph_history_window(c,catalogue,now,month_start,10800)}

BATTERY_NAMES={'iss':'Davis Main sensor (rain, temperature, solar, UV)','wind':'Davis Wind','greenhouse':'Davis Greenhouse and soil','ground':'Davis Ground temperature','ecowitt':'Ecowitt Wittboy','ecowitt_lightning':'Ecowitt lightning sensor','tempest':'Tempest'}

def battery_data(c,now):
 """Latest low-battery flag and radio signal per outdoor transmitter, with 7 and 30 day history."""
 out={'source':'sqlite-v3','updated':iso(now),'units':[]}
 if not c.execute("SELECT 1 FROM sqlite_master WHERE name='sensor_battery_health'").fetchone():return out
 for unit,name in BATTERY_NAMES.items():
  last=c.execute('SELECT timestamp_utc,low_battery,signal_dbm FROM sensor_battery_health WHERE unit=? ORDER BY timestamp_utc DESC LIMIT 1',(unit,)).fetchone()
  if not last:
   v0=c.execute("SELECT MAX(timestamp_utc) FROM sensor_voltage_health WHERE unit=?",(unit,)).fetchone() if c.execute("SELECT 1 FROM sqlite_master WHERE name='sensor_voltage_health'").fetchone() else None
   if not v0 or not v0[0]:continue
   last=(v0[0],None,None)
  item={'unit':unit,'name':name,'last_seen':iso(last[0]),'age_seconds':now-last[0],'low_battery':None if last[1] is None else bool(last[1]),'signal_dbm':last[2]}
  for days in (7,30):
   r=c.execute('SELECT COUNT(low_battery),SUM(low_battery),AVG(signal_dbm),MIN(signal_dbm),MIN(timestamp_utc) FROM sensor_battery_health WHERE unit=? AND timestamp_utc>=?',(unit,now-days*86400)).fetchone()
   item[f'low_minutes_{days}d']=int(r[1] or 0);item[f'samples_{days}d']=r[0];item[f'signal_avg_{days}d']=round(r[2],1) if r[2] is not None else None;item[f'signal_min_{days}d']=r[3]
  row=c.execute('SELECT MAX(timestamp_utc) FROM sensor_battery_health WHERE unit=? AND low_battery=1',(unit,)).fetchone()
  item['last_low']=iso(row[0]) if row and row[0] else None
  first=c.execute('SELECT MIN(timestamp_utc) FROM sensor_battery_health WHERE unit=?',(unit,)).fetchone()[0]
  if first is None:first=c.execute('SELECT MIN(timestamp_utc) FROM sensor_voltage_health WHERE unit=?',(unit,)).fetchone()[0]
  item['monitored_since']=iso(first or last[0])
  if c.execute("SELECT 1 FROM sqlite_master WHERE name='sensor_voltage_health'").fetchone():
   v=c.execute('SELECT timestamp_utc,voltage_v,aux_voltage_v,rssi_dbm,battery_level FROM sensor_voltage_health WHERE unit=? ORDER BY timestamp_utc DESC LIMIT 1',(unit,)).fetchone()
   if v and now-v[0]<=3600:
    item.update({'voltage_v':v[1],'aux_voltage_v':v[2],'battery_level':v[4]})
    if v[3] is not None:item['signal_dbm']=v[3]
    r=c.execute('SELECT MIN(voltage_v),MAX(voltage_v),AVG(voltage_v) FROM sensor_voltage_health WHERE unit=? AND timestamp_utc>=?',(unit,now-7*86400)).fetchone()
    item['voltage_min_7d']=r[0];item['voltage_max_7d']=r[1];item['voltage_avg_7d']=round(r[2],3) if r[2] is not None else None
  out['units'].append(item)
 return out

def write_minute_records(c,now,out_dir,force=False):
 path=out_dir/'weather_minute_records.json'
 try:previous=json.loads(path.read_text())
 except (OSError,ValueError):previous=None
 try:age=now-previous['updated_epoch']
 except (TypeError,KeyError):age=None
 has_archive=getattr(c,'has_archive',False)
 stale=age is None or not 0<=age<QUALITY_REFRESH_SECONDS or not isinstance(previous,dict) or bool(previous.get('archive'))!=has_archive or previous.get('record_version')!=RECORD_VERSION
 if force or stale:atomic_json(path,minute_records_data(c,now,previous))

def write_data_quality(c,now,out_dir,force=False):
 path=out_dir/'weather_data_quality.json'
 try:previous=json.loads(path.read_text())
 except (OSError,ValueError):previous=None
 try:age=now-dt.datetime.strptime(previous['updated_stations'],'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC).timestamp()
 except (TypeError,KeyError,ValueError):age=None
 feed=data_quality_data(c,now);feed['version']=3
 archive=getattr(c,'has_archive',False)
 if archive:feed['archive']=True
 # The first run after the archive appears needs one full recompute to pick up its months.
 if archive and not (isinstance(previous,dict) and previous.get('archive')):force=True
 link=link_quality_data(c,now)
 if link:feed['link']=link
 if not force and age is not None and 0<=age<QUALITY_REFRESH_SECONDS and previous.get('version')==3:
  feed['stations']=previous.get('stations',[]);feed['updated_stations']=previous['updated_stations']
 else:
  feed['stations']=station_quality_data(c,now,previous,full=force);feed['updated_stations']=iso(now)
 atomic_json(path,feed)

def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--db',type=Path,default=Path('/mnt/weathercam/data/harpenden_weather.db'))
 p.add_argument('--out-dir',type=Path,default=Path('/mnt/weathercam/logs/sqlite-published'))
 p.add_argument('--archive-db',type=Path,default=Path('/mnt/weathercam/data/harpenden_weather_archive.db'),help='optional read-only pre-2023 history')
 p.add_argument('--minutes',type=int,default=90)
 p.add_argument('--stale-seconds',type=int,default=300)
 p.add_argument('--now',type=int,help='Testing only: Unix UTC now')
 p.add_argument('--quality-only',action='store_true',help='Only rebuild weather_data_quality.json, then exit')
 p.add_argument('--quality-full',action='store_true',help='Recompute every month of the per-station quality feed')
 a=p.parse_args()
 if not a.db.is_file():p.error('Database not found')
 if not 5<=a.minutes<=1440 or not 60<=a.stale_seconds<=86400:p.error('Invalid retention/stale threshold')
 c=connect_ro(a.db,a.archive_db)
 try:
  if c.execute('PRAGMA user_version').fetchone()[0]!=3:raise RuntimeError('Expected schema v3')
  if a.quality_only:
   write_data_quality(c,a.now or int(dt.datetime.now(UTC).timestamp()),a.out_dir,a.quality_full)
   write_minute_records(c,a.now or int(dt.datetime.now(UTC).timestamp()),a.out_dir,a.quality_full)
   return
  ids,catalogue=sensor_ids(c,CURRENT);minute_ids,_=sensor_ids(c,MINUTE_FIELDS)
  now=a.now or int(dt.datetime.now(UTC).timestamp())
  current,latest=latest_values(c,ids,now,a.stale_seconds)
  updated=iso(latest) if latest else None
  core={**current,'updated':updated,'source':'sqlite-v3'}
  # Explicit compatibility placeholders. These cannot be fabricated from current canonical rows.
  aux=aux_values(c,now,a.stale_seconds)
  trends = one_hour_changes(c, catalogue, now)
  compat={**core,'dew_point_c':aux.get('dew_point_c'),'heat_index_c':aux.get('heat_index_c'),'wet_bulb_c':aux.get('wet_bulb_c'),'wind_chill_c':aux.get('wind_chill_c'),
    'wind_gust_max_today_mph':aux.get('wind_gust_max_today_mph'),'rain_today_mm':aux.get('rain_today_mm'),'sunshine_hours_today':aux.get('sunshine_hours_today'),
    'lightning_strikes_today':aux.get('lightning_strikes_today'),'lightning_distance':aux.get('lightning_distance'),'lightning_energy':aux.get('lightning_energy'),
    'cpu_load_percent':aux.get('cpu_load_percent'),'bridge_uptime_hours':aux.get('bridge_uptime_hours'),'storage_usage_percent':aux.get('storage_usage_percent'),
    'ram_usage_percent':aux.get('ram_usage_percent'),'power_consumption_w':aux.get('power_consumption_w'),'process_count':aux.get('process_count'),
    'bridge_data_age_s':aux.get('bridge_data_age_s'),'voltage_v':aux.get('voltage_v'),'current_a':aux.get('current_a'),'signal_min':aux.get('signal_min'),
    'signal_max':aux.get('signal_max'),'signal_day_min':aux.get('signal_day_min'),'signal_day_max':aux.get('signal_day_max'),
    'base_board_temperature_c':aux.get('base_board_temperature_c'),'rf_board_temperature_c':aux.get('rf_board_temperature_c')}

  compat.update(trends)

  stations={'updated':iso(now),'stations':station_status(c,catalogue,now,a.stale_seconds)}
  samples=minute_series(c,minute_ids,now,a.minutes)

  # Dedicated 24-hour Davis rainfall-rate observations.
  # Preserve actual minute timestamps; never derive rainfall
  # accumulation by summing rain-rate values.
  rain_id=catalogue.get((0,'rain0rate'))
  rain_samples=minute_series(
   c,
   {'rain_rate_mm_h':rain_id},
   now,
   1440
  ) if rain_id is not None else []

  rainfall_minute={
   'source':'sqlite-v3',
   'updated':iso(now),
   'station_id':0,
   'measurement':'rain_rate',
   'unit':'mm/h',
   'samples':rain_samples,
  }

  # Canonical completed-day rainfall with provenance.
  # Missing provenance remains NULL; never infer authority.
  rain_days=[
   {
    'date':day,
    'rain_mm':rain,
    'completeness_pct':completeness,
    'quality_flags':flags,
    'rainfall_source':classification,
    'rainfall_confidence':confidence,
   }
   for day,rain,completeness,flags,classification,confidence
   in c.execute(
    '''
    SELECT
     d.day,
     d.rain_mm,
     d.completeness_pct,
     d.quality_flags,
     p.classification,
     p.confidence
    FROM daily_summary d
    LEFT JOIN rainfall_provenance p
      ON p.day_utc=d.day
    ORDER BY d.day
    '''
   )
  ]

  rainfall_daily={
   'source':'sqlite-v3',
   'updated':iso(now),
   'unit':'mm',
   'days':rain_days,
  }

  # Observed intraday cumulative rainfall counter.
  # Values are actual Meteobridge sumday observations, not
  # accumulation inferred from rain rate.
  rainfall_today_samples=[
   {
    't':iso(ts),
    'rain_today_mm':rain,
   }
   for ts,rain in c.execute(
    '''
    SELECT timestamp_utc,rain_today_mm
    FROM weather_daily_observation
    WHERE day_utc=date('now')
      AND rain_today_mm IS NOT NULL
    ORDER BY timestamp_utc
    '''
   )
  ]

  rainfall_today={
   'source':'sqlite-v3',
   'updated':iso(now),
   'measurement':'rain_today',
   'unit':'mm',
   'samples':rainfall_today_samples,
  }

  minute={
      'source':'sqlite-v3',
      'updated':iso(now),
      'samples':samples,
  }
  series_samples = series_data(c, catalogue, now)

  series = {
      'source':'sqlite-v3',
      'updated':iso(now),
      'samples':series_samples,
  }
  daily_log = daily_log_data(
      c,
      catalogue,
      now,
  )
  daily_log = {
      'source':'sqlite-v3',
      'updated':iso(now),
      **daily_log,
  }
  history = history_data(
      c,
      daily_log,
      now,
  )
  # weather-live mirrors compatible current fields; browser receives only generated data.
  atomic_json(a.out_dir/'weather-live.json',compat)
  # The legacy Meteobridge process can also upload weather-live.json.
  atomic_json(a.out_dir/'weather_indoor_humidity.json',indoor_humidity_feed(c,catalogue,now,a.stale_seconds))
  atomic_json(a.out_dir/'weather_live.json',compat)
  atomic_json(a.out_dir/'weather_station.json',compat)
  atomic_json(a.out_dir/'weather-stations.json',stations)
  atomic_json(a.out_dir/'weather_stations_compare.json',compare_data(c,catalogue,now))
  atomic_json(a.out_dir/'weather_daily_history.json',daily_history_data(c,now))
  write_data_quality(c,now,a.out_dir,a.quality_full)
  write_minute_records(c,now,a.out_dir,a.quality_full)
  atomic_json(a.out_dir/'weather_graph_history.json',graph_history_data(c,catalogue,now))
  atomic_json(a.out_dir/'weather_sensor_battery.json',battery_data(c,now))
  atomic_json(a.out_dir/'weather_station_minute.json',minute)
  atomic_json(a.out_dir/'weather_rainfall_minute.json',rainfall_minute)
  atomic_json(a.out_dir/'weather_rainfall_daily.json',rainfall_daily)
  atomic_json(
   a.out_dir/'weather_rainfall_today.json',
   rainfall_today
  )
  atomic_json(a.out_dir/'weather_station_series.json',series)
  atomic_json(
    a.out_dir/'weather_station_daily_log.json',
    daily_log,
  )
  atomic_json(
    a.out_dir/'weather_station_history.json',
    history,
  )
  print('Published from read-only SQLite:',a.db)
  print('Output directory:',a.out_dir)
  print('Current updated:',updated,'minute samples:',len(samples),'per-sensor stale threshold:',a.stale_seconds)
  for st in stations['stations']:print(f"  station {st['station_id']} online={st['online']} last={st['last_observation']}")
 finally:c.close()
if __name__=='__main__':main()
