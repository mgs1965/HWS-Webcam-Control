#!/usr/bin/env python3
"""Read-only SQLite -> dashboard JSON publisher for Harpenden Weather Station.

Reads harpenden_weather.db using SQLite mode=ro and writes generated JSON only.
Never contacts Meteobridge and never modifies SQLite. Initial release generates:
  weather-live.json          latest Davis canonical readings
  weather-stations.json      availability/latest observation for all 3 stations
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

def connect_ro(path):
 uri='file:'+quote(str(path.resolve()),safe='/')+'?mode=ro'
 c=sqlite3.connect(uri,uri=True,timeout=20);c.execute('PRAGMA query_only=ON');return c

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

def station_status(c,catalogue,now,stale):
 out=[]
 for st,name in STATION_NAMES.items():
  sid=catalogue.get((st,PRIMARY[st]));row=None
  if sid:row=c.execute('SELECT timestamp_utc,value FROM sensor_observation WHERE sensor_id=? ORDER BY timestamp_utc DESC LIMIT 1',(sid,)).fetchone()
  last=row[0] if row else None
  age=(now-last) if last is not None else None
  out.append({'station_id':st,'name':name,'online':age is not None and age<=stale,
              'last_observation':iso(last) if last is not None else None,
              'age_seconds':age,'primary_temperature_c':row[1] if row and finite(row[1]) else None})
 return out

def minute_series(c,ids,now,minutes):
 start=now-minutes*60
 by_ts={}
 # Query each indexed sensor independently, then coalesce onto minute timestamps.
 for field,sid in ids.items():
  for ts,value in c.execute('SELECT timestamp_utc,value FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<=? ORDER BY timestamp_utc',(sid,start,now)):
   if finite(value):by_ts.setdefault(ts,{'t':iso(ts)})[field]=value
 fields=list(ids)
 rows=[]
 for ts,row in sorted(by_ts.items()):
  # Preserve null for unavailable measurements; do not forward-fill stale data.
  for field in fields:row.setdefault(field,None)
  rows.append(row)
 return rows

def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--db',type=Path,default=Path('/mnt/weathercam/data/harpenden_weather.db'))
 p.add_argument('--out-dir',type=Path,default=Path('/mnt/weathercam/logs/sqlite-published'))
 p.add_argument('--minutes',type=int,default=90)
 p.add_argument('--stale-seconds',type=int,default=300)
 p.add_argument('--now',type=int,help='Testing only: Unix UTC now')
 a=p.parse_args()
 if not a.db.is_file():p.error('Database not found')
 if not 5<=a.minutes<=1440 or not 60<=a.stale_seconds<=86400:p.error('Invalid retention/stale threshold')
 c=connect_ro(a.db)
 try:
  if c.execute('PRAGMA user_version').fetchone()[0]!=3:raise RuntimeError('Expected schema v3')
  ids,catalogue=sensor_ids(c,CURRENT);minute_ids,_=sensor_ids(c,MINUTE_FIELDS)
  now=a.now or int(dt.datetime.now(UTC).timestamp())
  current,latest=latest_values(c,ids,now,a.stale_seconds)
  updated=iso(latest) if latest else None
  core={**current,'updated':updated,'source':'sqlite-v3'}
  # Explicit compatibility placeholders. These cannot be fabricated from current canonical rows.
  compat={**core,'dew_point_c':None,'heat_index_c':None,'wet_bulb_c':None,'wind_chill_c':None,
    'wind_gust_max_today_mph':None,'rain_today_mm':None,'sunshine_hours_today':None,
    'lightning_strikes_today':None,'lightning_distance':None,'lightning_energy':None,
    'cpu_load_percent':None,'bridge_uptime_hours':None,'storage_usage_percent':None,
    'ram_usage_percent':None,'power_consumption_w':None,'process_count':None,
    'bridge_data_age_s':None,'voltage_v':None,'current_a':None,'signal_min':None,
    'signal_max':None,'signal_day_min':None,'signal_day_max':None,
    'base_board_temperature_c':None,'rf_board_temperature_c':None}
  stations={'updated':iso(now),'stations':station_status(c,catalogue,now,a.stale_seconds)}
  samples=minute_series(c,minute_ids,now,a.minutes)
  minute={'updated':iso(now),'samples':samples}
  # weather-live mirrors compatible current fields; browser receives only generated data.
  atomic_json(a.out_dir/'weather-live.json',compat)
  atomic_json(a.out_dir/'weather_station.json',compat)
  atomic_json(a.out_dir/'weather-stations.json',stations)
  atomic_json(a.out_dir/'weather_station_minute.json',minute)
  print('Published from read-only SQLite:',a.db)
  print('Output directory:',a.out_dir)
  print('Current updated:',updated,'minute samples:',len(samples),'per-sensor stale threshold:',a.stale_seconds)
  for st in stations['stations']:print(f"  station {st['station_id']} online={st['online']} last={st['last_observation']}")
 finally:c.close()
if __name__=='__main__':main()
