#!/usr/bin/env python3
"""Harpenden direct Meteobridge -> SQLite v3.3 minute aggregator.

Stages exact-second physical samples durably, then finalizes closed UTC minutes
into sensor_observation. Arithmetic sensors use mean/min/max; direction uses a
circular mean; lightning event/counter fields use latest sample. Rolling rain
sum1 is diagnostic-only; the separate Wittboy hour mode uses archived minutes.

Default is one read-only probe. Database writes require --all-sensors --commit.
"""
import argparse, base64, datetime as dt, html, json, math, os, re, signal, sqlite3, sys, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path
UTC=dt.timezone.utc
STOP=False
FLAG_ENERGY=2097152
FLAG_DISTANCE=4194304
FLAG_LIVE_MINUTE=67108864
CARRY_MAX_SECONDS=160
RAIN_TOTAL_CODES={'rain0total','rain1!0total','rain1!1total','rain2!0total'}
WITTBOY_RAIN='rain1!1total'
RAIN_ARCHIVE_SOURCE='meteobridge:minute-history:wittboy'
# Meteobridge keeps exact per-minute rain for every gauge; the live sum1 reading cannot be aligned to a closed minute.
RAIN_ARCHIVE_SENSORS=((1,WITTBOY_RAIN),(0,'rain0total'),(2,'rain2!0total'))
DIRECTION_CODES={'wind0dir','wind1dir','wind2!0dir'}
LATEST_CODES={'lgt1!0dist','lgt1!0energy','lgt1!0total','lgt2!0dist','lgt2!0energy','lgt2!0total'}
M=[]
def add(st,code,physical,unit,lo,hi,flags=0):M.append((st,code,physical,unit,lo,hi,flags))
for code,physical,unit,lo,hi in [
 ('th0temp','th0!0temp','c',-60,60),('th0hum','th0!0hum','percent',0,100),('thb0temp','thb0temp','c',-60,60),
 ('thb0hum','thb0hum','percent',0,100),
 ('thb0press','thb0!0press','hpa',800,1150),('thb0seapress','thb0!0seapress','hpa',800,1150),
 ('rain0rate','rain0!0rate','mmh',0,500),('rain0total','rain0!0total','mm',0,500),
 ('wind0wind','wind0!0wind','mph',0,250),('wind0avgwind','wind0!0avgwind','mph',0,250),('wind0dir','wind0!0dir','degree',0,360),
 ('sol0rad','sol0!0rad','wm2',0,1800),('uv0index','uv0!0index','index',0,20),
 ('t3temp','t3temp','c',-60,60),('th10temp','th10temp','c',-60,60),('th10hum','th10hum','cbar',0,200),('th11temp','th11temp','c',-60,60)]:add(0,code,physical,unit,lo,hi)
for code,unit,lo,hi,flag in [
 ('th1!0temp','c',-60,60,0),('th1!0hum','percent',0,100,0),('thb1!0temp','c',-60,60,0),('thb1!0hum','percent',0,100,0),
 ('thb1!0press','hpa',800,1150,0),('thb1!0seapress','hpa',800,1150,0),('rain1!0rate','mmh',0,500,0),('rain1!0total','mm',0,500,0),
 ('rain1!1rate','mmh',0,500,0),('rain1!1total','mm',0,500,0),('sol1!0rad','wm2',0,1800,0),('uv1!0index','index',0,20,0),
 ('wind1wind','mph',0,250,0),('wind1avgwind','mph',0,250,0),('wind1dir','degree',0,360,0),
 ('lgt1!0dist','km',0,40,0),('lgt1!0energy','raw',0,1e12,FLAG_ENERGY),('lgt1!0total','count',0,100000,0)]:add(1,code,code,unit,lo,hi,flag)
for code,unit,lo,hi,flag in [
 ('th2!0temp','c',-60,60,0),('th2!0hum','percent',0,100,0),('thb2!0temp','c',-60,60,0),('thb2!0hum','percent',0,100,0),
 ('thb2!0press','hpa',800,1150,0),('thb2!0seapress','hpa',800,1150,0),('rain2!0rate','mmh',0,500,0),('rain2!0total','mm',0,500,0),
 ('wind2!0wind','mph',0,250,0),('wind2!0avgwind','mph',0,250,0),('wind2!0dir','degree',0,360,0),
 ('sol2!0rad','wm2',0,1800,0),('uv2!0index','index',0,20,0),('lgt2!0dist','km',0,100,FLAG_DISTANCE),
 ('lgt2!0energy','raw',0,1e12,FLAG_ENERGY),('lgt2!0total','count',0,100000,0)]:add(2,code,code,unit,lo,hi,flag)
assert len(M)==51

HEALTH_FIELDS = (
 ('cpu_load_percent','data10num-act'),('uptime_hours','data11num-act'),
 ('storage_usage_percent','data12num-act'),('ram_usage_percent','data13num-act'),
 ('power_consumption_w','data14num-act'),('process_count','data15num-act'),
 ('data_age_seconds','data16num-act'),('voltage_v','data17num-act'),
 ('current_a','data18num-act'),('signal_min_db','th0signal-min5'),
 ('signal_max_db','th0signal-max5'),('base_board_temperature_c','thb9temp-act=c'),
 ('rf_board_temperature_c','thb0temp-act=c'),
)

DERIVED_FIELDS = (
 ('dew_point_c','th0dew-act=c'),('heat_index_c','th0heatindex-act=c'),
 ('wet_bulb_c','th0wetbulb-act=c'),('wind_chill_c','wind0chill-act=c'),
 ('lightning_distance','lgt0distance-act'),('lightning_energy','lgt0energy-act'),
)
# Davis transmitters report a low-battery flag (0 ok, 1 low) and a radio signal strength, not a voltage.
BATTERY_UNITS = (
 ('iss','Main sensor (rain, temperature, solar, UV)',('th0lowbat-act','rain0lowbat-act','sol0lowbat-act','uv0lowbat-act'),'th0signal-act'),
 ('wind','Wind',('wind0lowbat-act',),'wind0signal-act'),
 ('greenhouse','Greenhouse and soil',('th11lowbat-act','th10lowbat-act'),'th11signal-act'),
 ('ground','Ground temperature',('t3lowbat-act',),'t3signal-act'),
 ('ecowitt','Ecowitt Wittboy',('th1!0lowbat-act','wind1!0lowbat-act','rain1!1lowbat-act','sol1!0lowbat-act'),None),
 ('tempest','Tempest',('th2!0lowbat-act','wind2!0lowbat-act','rain2!0lowbat-act','sol2!0lowbat-act','uv2!0lowbat-act'),None),
)
BATTERY_FIELDS = tuple((f'{unit}_low{i}',expr) for unit,_n,lows,_s in BATTERY_UNITS for i,expr in enumerate(lows))+tuple((f'{unit}_signal',sig) for unit,_n,_l,sig in BATTERY_UNITS if sig)
DAILY_FIELDS = (
 ('rain_today_mm','rain0total-sumday=mm'),
 ('wind_gust_max_today_mph','wind0wind-dmax=mph'),
 ('sunshine_hours_today','sol0total-daysum'),
 ('lightning_strikes_today','lgt0total-daysum'),
)
PROBES=[next(r for r in M if r[1]==c) for c in ('th0temp','th1!0temp','th2!0temp')]

def config(path):
 env={}
 if path.is_file():
  for line in path.read_text().splitlines():
   line=line.strip()
   if not line or line.startswith('#') or '=' not in line:continue
   k,v=line.split('=',1);env[k.removeprefix('export ').strip()]=v.strip().strip('"').strip("'")
 elif not os.getenv('HWS_METEOBRIDGE_URL'):
  raise ValueError('Environment file unavailable and HWS_METEOBRIDGE_URL not supplied')
 return {**env,**os.environ}
def endpoint(raw):
 if not raw:raise ValueError('HWS_METEOBRIDGE_URL missing')
 raw=raw.strip()
 if not raw.lower().startswith(('http://','https://')):raw='http://'+raw
 u=urllib.parse.urlsplit(raw)
 if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment:raise ValueError('Invalid Meteobridge URL')
 if u.path not in ('','/','/cgi-bin/template.cgi'):raise ValueError('Unexpected Meteobridge path')
 return urllib.parse.urlunsplit((u.scheme,u.netloc,'/cgi-bin/template.cgi','',''))
def fetch(rows,base,env,timeout):
 fields=[]
 conv={'c':'c','percent':'','hpa':'hpa','mmh':'mmh','mm':'mm','mph':'mph','degree':'','wm2':'','index':'','cbar':'','km':'km','raw':'','count':''}
 for i,(_,code,physical,unit,_,_,_) in enumerate(rows):
  expr=f'{physical}-sum1=mm' if code in RAIN_TOTAL_CODES else f'{physical}-act'+(f'={conv[unit]}' if conv[unit] else '')
  fields.extend(((f'v{i}',expr),(f't{i}',f'{physical}-lasttime=utc')))
 if rows and rows[0][0]==0:
  fields.extend((f'h{i}',expr) for i,(_name,expr) in enumerate(HEALTH_FIELDS))
  fields.extend((f'd{i}',expr) for i,(_name,expr) in enumerate(DERIVED_FIELDS))
  fields.extend((f'y{i}',expr) for i,(_name,expr) in enumerate(DAILY_FIELDS))
  fields.extend((f'b{i}',expr) for i,(_name,expr) in enumerate(BATTERY_FIELDS))
 template=';'.join(f'{k}=[{e}]' for k,e in fields);url=base+'?template='+urllib.parse.quote(template,safe='')
 with urllib.request.urlopen(urllib.request.Request(url,headers=request_headers(env)),timeout=timeout) as response:
  raw=response.read(65537)
  if len(raw)>65536:raise ValueError('Response exceeded 64KiB')
 values={}
 for part in raw.decode('utf-8','replace').replace('\n',';').split(';'):
  k,sep,v=part.partition('=')
  if sep:values[k.strip()]=v.strip()
 return values
def request_headers(env):
 headers={'User-Agent':'HWS-Meteobridge-v3.3/1'};password=env.get('HWS_METEOBRIDGE_PASSWORD','')
 if password:
  user=env.get('HWS_METEOBRIDGE_USER','meteobridge');headers['Authorization']='Basic '+base64.b64encode(f'{user}:{password}'.encode()).decode()
 return headers

def fetch_rain_archive(base,env,hour,timeout,code=WITTBOY_RAIN):
 stamp=dt.datetime.fromtimestamp(hour,UTC)
 form={'page':'7','subpage':'2','debug':'0','session':'','stype':'',
       'xhistsensor':code,'xhistyear':stamp.year,'xhistmonth':stamp.month,
       'xhistday':stamp.day,'xhisthour':stamp.hour,'setdate':'set date'}
 url=base.removesuffix('template.cgi')+'meteobridge'
 req=urllib.request.Request(url,data=urllib.parse.urlencode(form).encode(),headers=request_headers(env))
 with urllib.request.urlopen(req,timeout=timeout) as response:
  raw=response.read(2097153)
 if len(raw)>2097152:raise ValueError('Rain archive response exceeded 2 MiB')
 return parse_rain_archive(raw.decode('utf-8','replace'),hour,code)

def parse_rain_archive(text,hour,code=WITTBOY_RAIN):
 pattern=rf"edit\('{re.escape(code)}','\d\d:\d\d',(\d+),'[^']*',\d+,'val',(-?\d+),(-?\d+),(-?\d+),\d+\)"
 rows={}
 for match in re.finditer(pattern,html.unescape(text)):
  epoch,raw,minimum,maximum=map(int,match.groups())
  if epoch in rows:raise ValueError(f'Duplicate rain archive minute: {epoch}')
  rows[epoch]=raw if all(0<=v<=500000 for v in (raw,minimum,maximum)) else None
 if rows.keys()!=set(range(hour,hour+3600,60)):
  raise ValueError('Rain archive did not return exactly the requested 60 UTC minutes')
 return rows

def eligible_rain_minutes(rows,hour,previous):
 accepted={};unavailable=reconnect=0
 for epoch in range(hour,hour+3600,60):
  raw=rows[epoch]
  if raw is None:unavailable+=1
  # A nonzero increment after a gap can include rain accumulated while offline.
  elif raw>0 and previous is None:reconnect+=1
  else:accepted[epoch]=raw/1000
  previous=raw
 return accepted,unavailable,reconnect

def write_rain_archive(db,hour,rows,station=1,code=WITTBOY_RAIN):
 mapping=[r for r in M if r[1]==code]
 source,sensors=validate_db(db,mapping);sid=sensors[station,code]
 c=sqlite3.connect(db.resolve().as_uri()+'?mode=rw',uri=True,timeout=30)
 try:
  c.execute('PRAGMA foreign_keys=ON')
  with c:
   c.execute('BEGIN IMMEDIATE')
   existing=dict(c.execute('SELECT timestamp_utc,value FROM sensor_observation WHERE sensor_id=? AND timestamp_utc>=? AND timestamp_utc<?',(sid,hour,hour+3600)))
   conflicts=[t for t,v in rows.items() if t in existing and (existing[t] is None or not math.isclose(existing[t],v,rel_tol=0,abs_tol=1e-6))]
   if conflicts:raise ValueError(f'Rain archive conflicts with {len(conflicts)} stored minute(s); no rows written')
   pending={t:v for t,v in rows.items() if t not in existing}
   if not pending:return 0
   batch=c.execute('''INSERT INTO import_batch(source_system_id,source_path,selection_start,selection_end,started_at,completed_at,status,message,rows_read,rows_inserted,rows_rejected)
    VALUES(?,?,?,?,datetime('now'),datetime('now'),'completed','Timestamped Meteobridge rain archive minutes',?,?,?)''',
    (source,RAIN_ARCHIVE_SOURCE,dt.datetime.fromtimestamp(hour,UTC).isoformat(),
     dt.datetime.fromtimestamp(hour+3600,UTC).isoformat(),60,len(pending),60-len(rows))).lastrowid
   c.executemany('''INSERT INTO sensor_observation(timestamp_utc,sensor_id,value,source_resolution_minutes,import_batch_id,quality_flags)
    VALUES(?,?,?,1,?,0)''',((epoch,sid,value,batch) for epoch,value in pending.items()))
  return len(pending)
 finally:c.close()

def collect_rain(a,base,env):
 last=int(dt.datetime.now(UTC).timestamp())//3600*3600-3600
 failures=0
 hours=[int(dt.datetime.fromisoformat(h.strip()).replace(tzinfo=UTC).timestamp())//3600*3600 for h in a.rain_at.split(',')] if a.rain_at else range(last-3600*(a.rain_hours-1),last+1,3600)
 for hour in hours:
  for station,code in RAIN_ARCHIVE_SENSORS:
   try:
    rows=fetch_rain_archive(base,env,hour,a.timeout,code)
    previous=fetch_rain_archive(base,env,hour-3600,a.timeout,code)[hour-60] if (rows[hour] or 0)>0 else None
    accepted,unavailable,reconnect=eligible_rain_minutes(rows,hour,previous)
    count=write_rain_archive(a.db,hour,accepted,station,code) if a.commit else 0
   except (urllib.error.URLError,TimeoutError,OSError,ValueError,sqlite3.Error) as exc:
    failures+=1;print(f'Rain {code} hour={dt.datetime.fromtimestamp(hour,UTC).isoformat()} failed: {type(exc).__name__}: {exc}',flush=True);continue
   print(f'Rain {code} hour={dt.datetime.fromtimestamp(hour,UTC).isoformat()} eligible={len(accepted)} '
         f'total_mm={sum(accepted.values()):.3f} unavailable={unavailable} after_gap={reconnect} written={count} commit={a.commit}',flush=True)
 return 1 if failures else 0
def parse(rows,values,now,max_age):
 accepted=[];rejected=[]
 for i,(st,code,physical,unit,lo,hi,flags) in enumerate(rows):
  v=values.get(f'v{i}','');t=values.get(f't{i}','')
  if code in RAIN_TOTAL_CODES:
   rejected.append((code,f'sum1={v!r}; write disabled pending minute-window alignment'));continue
  if not v or not t or '[' in v or '[' in t or v=='--' or t=='--':rejected.append((code,'unavailable'));continue
  try:
   value=float(v)
   if not math.isfinite(value) or not lo<=value<=hi:raise ValueError('range')
   if not re.fullmatch(r'\d{14}',t):raise ValueError('timestamp format')
   observed=dt.datetime.strptime(t,'%Y%m%d%H%M%S').replace(tzinfo=UTC);epoch=int(observed.timestamp());age=(now-observed).total_seconds()
   if age < -120 or age > max_age:raise ValueError(f'stale/future ({age:.0f}s)')
   accepted.append((st,code,epoch,value,flags,t))
  except (ValueError,OverflowError) as exc:rejected.append((code,str(exc)))
 return accepted,rejected
def parse_health(values):
 out={}
 for i,(name,_expr) in enumerate(HEALTH_FIELDS):
  raw=values.get(f'h{i}','')
  if not raw or raw=='--' or '[' in raw:continue
  try:
   value=float(raw)
   if math.isfinite(value):out[name]=value
  except ValueError:pass
 return out

def write_health(db,health,now):
 if not health:return 0
 columns=['cpu_load_percent','uptime_hours','storage_usage_percent','ram_usage_percent',
  'power_consumption_w','voltage_v','current_a','process_count','data_age_seconds',
  'signal_min_db','signal_max_db','base_board_temperature_c','rf_board_temperature_c']
 c=sqlite3.connect(db,timeout=30)
 try:
  actual=[r[1] for r in c.execute('PRAGMA table_info(meteobridge_health)')]
  expected=['timestamp_utc',*columns,'quality_flags']
  if actual!=expected:raise ValueError('Unexpected meteobridge_health schema: '+repr(actual))
  minute=int(now.timestamp())//60*60
  vals=[health.get(k) for k in columns]
  if not any(v is not None for v in vals):return 0
  with c:
   c.execute('''INSERT INTO meteobridge_health(
    timestamp_utc,cpu_load_percent,uptime_hours,storage_usage_percent,ram_usage_percent,
    power_consumption_w,voltage_v,current_a,process_count,data_age_seconds,signal_min_db,
    signal_max_db,base_board_temperature_c,rf_board_temperature_c,quality_flags)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)
    ON CONFLICT(timestamp_utc) DO UPDATE SET
    cpu_load_percent=excluded.cpu_load_percent,uptime_hours=excluded.uptime_hours,
    storage_usage_percent=excluded.storage_usage_percent,ram_usage_percent=excluded.ram_usage_percent,
    power_consumption_w=excluded.power_consumption_w,voltage_v=excluded.voltage_v,
    current_a=excluded.current_a,process_count=excluded.process_count,
    data_age_seconds=excluded.data_age_seconds,signal_min_db=excluded.signal_min_db,
    signal_max_db=excluded.signal_max_db,base_board_temperature_c=excluded.base_board_temperature_c,
    rf_board_temperature_c=excluded.rf_board_temperature_c''',(minute,*vals))
  return sum(v is not None for v in vals)
 finally:c.close()

def parse_optional_fields(values,fields,prefix):
 out={}
 for i,(name,_expr) in enumerate(fields):
  raw=values.get(f'{prefix}{i}','')
  if not raw or raw=='--' or '[' in raw:continue
  try:
   value=float(raw)
   if math.isfinite(value):
    if name=='sunshine_hours_today' and value>24:value/=60.0
    out[name]=value
  except ValueError:pass
 return out

def battery_rows(values):
 """[(unit, low_battery 0/1 or None, signal dBm or None)] from the b* template fields."""
 got=parse_optional_fields(values,BATTERY_FIELDS,'b');out=[]
 for unit,_name,lows,_sig in BATTERY_UNITS:
  flags=[got[f'{unit}_low{i}'] for i in range(len(lows)) if f'{unit}_low{i}' in got]
  signal=got.get(f'{unit}_signal')
  if flags or signal is not None:out.append((unit,int(max(flags)>=1) if flags else None,signal))
 return out

def write_battery(db,rows,now):
 if not rows:return 0
 c=sqlite3.connect(db,timeout=30)
 try:
  minute=int(now.timestamp())//60*60
  with c:
   c.execute('CREATE TABLE IF NOT EXISTS sensor_battery_health(timestamp_utc INTEGER NOT NULL,unit TEXT NOT NULL,low_battery INTEGER,signal_dbm REAL,PRIMARY KEY(timestamp_utc,unit)) WITHOUT ROWID')
   c.executemany('INSERT OR REPLACE INTO sensor_battery_health(timestamp_utc,unit,low_battery,signal_dbm) VALUES(?,?,?,?)',[(minute,u,l,s) for u,l,s in rows])
  return len(rows)
 finally:c.close()

def write_derived_daily(db,derived,daily,now):
 c=sqlite3.connect(db,timeout=30)
 try:
  minute=int(now.timestamp())//60*60;day=now.date().isoformat()
  with c:
   c.execute("CREATE TABLE IF NOT EXISTS derived_weather_observation(timestamp_utc INTEGER PRIMARY KEY,dew_point_c REAL,heat_index_c REAL,wet_bulb_c REAL,wind_chill_c REAL,lightning_distance REAL,lightning_energy REAL,quality_flags INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID")
   c.execute("CREATE TABLE IF NOT EXISTS weather_daily(day_utc TEXT PRIMARY KEY,rain_today_mm REAL,wind_gust_max_today_mph REAL,sunshine_hours_today REAL,lightning_strikes_today REAL,updated_at_utc TEXT NOT NULL,quality_flags INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID")
   c.execute("""
    CREATE TABLE IF NOT EXISTS weather_daily_observation(
     timestamp_utc INTEGER PRIMARY KEY,
     day_utc TEXT NOT NULL,
     rain_today_mm REAL,
     wind_gust_max_today_mph REAL,
     sunshine_hours_today REAL,
     lightning_strikes_today REAL,
     quality_flags INTEGER NOT NULL DEFAULT 0
    ) WITHOUT ROWID
   """)
   c.execute("""
    CREATE INDEX IF NOT EXISTS idx_weather_daily_observation_day
    ON weather_daily_observation(day_utc,timestamp_utc)
   """)
   dk=['dew_point_c','heat_index_c','wet_bulb_c','wind_chill_c','lightning_distance','lightning_energy'];dv=[derived.get(k) for k in dk]
   if any(v is not None for v in dv):
    c.execute("INSERT INTO derived_weather_observation(timestamp_utc,dew_point_c,heat_index_c,wet_bulb_c,wind_chill_c,lightning_distance,lightning_energy,quality_flags) VALUES(?,?,?,?,?,?,?,0) ON CONFLICT(timestamp_utc) DO UPDATE SET dew_point_c=excluded.dew_point_c,heat_index_c=excluded.heat_index_c,wet_bulb_c=excluded.wet_bulb_c,wind_chill_c=excluded.wind_chill_c,lightning_distance=excluded.lightning_distance,lightning_energy=excluded.lightning_energy",(minute,*dv))
   yk=['rain_today_mm','wind_gust_max_today_mph','sunshine_hours_today','lightning_strikes_today'];yv=[daily.get(k) for k in yk]
   if any(v is not None for v in yv):
    c.execute("INSERT INTO weather_daily(day_utc,rain_today_mm,wind_gust_max_today_mph,sunshine_hours_today,lightning_strikes_today,updated_at_utc,quality_flags) VALUES(?,?,?,?,?,?,0) ON CONFLICT(day_utc) DO UPDATE SET rain_today_mm=excluded.rain_today_mm,wind_gust_max_today_mph=excluded.wind_gust_max_today_mph,sunshine_hours_today=excluded.sunshine_hours_today,lightning_strikes_today=excluded.lightning_strikes_today,updated_at_utc=excluded.updated_at_utc",(day,*yv,now.isoformat()))

    # Retain observed daily counters at minute resolution.
    # rain_today_mm is the actual Meteobridge sumday value.
    c.execute("""
     INSERT INTO weather_daily_observation(
      timestamp_utc,
      day_utc,
      rain_today_mm,
      wind_gust_max_today_mph,
      sunshine_hours_today,
      lightning_strikes_today,
      quality_flags
     )
     VALUES(?,?,?,?,?,?,0)
     ON CONFLICT(timestamp_utc) DO UPDATE SET
      day_utc=excluded.day_utc,
      rain_today_mm=excluded.rain_today_mm,
      wind_gust_max_today_mph=excluded.wind_gust_max_today_mph,
      sunshine_hours_today=excluded.sunshine_hours_today,
      lightning_strikes_today=excluded.lightning_strikes_today,
      quality_flags=excluded.quality_flags
    """,(minute,day,*yv))

    # Retain the current day plus eight preceding days.
    c.execute("""
     DELETE FROM weather_daily_observation
     WHERE timestamp_utc<?
    """,(minute-8*86400,))
  return sum(v is not None for v in dv),sum(v is not None for v in yv)
 finally:c.close()

def validate_db(db,rows):
 uri='file:'+urllib.parse.quote(str(db.resolve()),safe='/')+'?mode=ro';c=sqlite3.connect(uri,uri=True)
 try:
  if c.execute('PRAGMA user_version').fetchone()[0]!=3:raise ValueError('Destination must be schema v3')
  source=c.execute("SELECT id FROM source_system WHERE code='METEOBRIDGE_LIVE'").fetchone()
  if not source:raise ValueError('METEOBRIDGE_LIVE source missing')
  sensors={(st,code):sid for sid,st,code in c.execute('SELECT id,station_id,code FROM sensor')};missing=[(st,code) for st,code,*_ in rows if (st,code) not in sensors]
  if missing:raise ValueError('Missing sensor mappings: '+repr(missing))
  return source[0],sensors
 finally:c.close()
def circular_mean(values):
 x=sum(math.cos(math.radians(v)) for _,v,_ in values);y=sum(math.sin(math.radians(v)) for _,v,_ in values)
 return (math.degrees(math.atan2(y,x))+360)%360 if x or y else values[-1][1]
def aggregate(code,rows):
 # rows: source_epoch,value,quality_flags
 rows=sorted(rows);flags=FLAG_LIVE_MINUTE
 for _,_,f in rows:flags|=f
 if code in DIRECTION_CODES:return circular_mean(rows),None,None,None,None,flags
 if code in LATEST_CODES:
  ts,v,_=rows[-1];return v,v,v,ts,ts,flags
 vals=[v for _,v,_ in rows];mn=min(rows,key=lambda x:x[1]);mx=max(rows,key=lambda x:x[1])
 return sum(vals)/len(vals),mn[1],mx[1],mn[0],mx[0],flags
def ensure_tables(c):
 c.executescript('''
 CREATE TABLE IF NOT EXISTS hws_direct_raw_sample(
  sensor_id INTEGER NOT NULL REFERENCES sensor(id),source_epoch INTEGER NOT NULL,value REAL NOT NULL,
  quality_flags INTEGER NOT NULL,collected_at_utc TEXT NOT NULL,finalized INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(sensor_id,source_epoch));
 CREATE INDEX IF NOT EXISTS idx_hws_raw_finalize ON hws_direct_raw_sample(finalized,source_epoch,sensor_id);
 CREATE TABLE IF NOT EXISTS hws_direct_minute_conflict(
  timestamp_utc INTEGER NOT NULL,sensor_id INTEGER NOT NULL,existing_value REAL,new_value REAL,
  sample_count INTEGER NOT NULL,recorded_at_utc TEXT NOT NULL,PRIMARY KEY(timestamp_utc,sensor_id));
 ''')
 bit=FLAG_LIVE_MINUTE;name='LIVE_MINUTE_AGGREGATE';old=c.execute('SELECT code FROM quality_flag WHERE bit=?',(bit,)).fetchone()
 if old and old[0]!=name:raise ValueError('Quality flag bit already occupied')
 old=c.execute('SELECT bit FROM quality_flag WHERE code=?',(name,)).fetchone()
 if old and old[0]!=bit:raise ValueError('Quality flag code already occupied')
 c.execute('INSERT OR IGNORE INTO quality_flag(bit,code,description) VALUES(?,?,?)',(bit,name,'Finalized minute aggregation from exact-time live samples'))
def stage(db,accepted,sensors,now):
 c=sqlite3.connect(db,timeout=30)
 try:
  c.execute('PRAGMA busy_timeout=30000');c.execute('PRAGMA foreign_keys=ON')
  with c:
   ensure_tables(c);added=duplicate=0
   for st,code,epoch,value,flags,_stamp in accepted:
    cur=c.execute('INSERT OR IGNORE INTO hws_direct_raw_sample(sensor_id,source_epoch,value,quality_flags,collected_at_utc) VALUES(?,?,?,?,?)',(sensors[(st,code)],epoch,value,flags,now.isoformat()))
    if cur.rowcount:added+=1
    else:duplicate+=1
  return added,duplicate
 finally:c.close()
def finalize(db,source,code_by_sid,now,lag_minutes,retention_days):
 current=int(now.timestamp())//60*60;cutoff=current-lag_minutes*60
 c=sqlite3.connect(db,timeout=30)
 try:
  c.execute('PRAGMA busy_timeout=30000');c.execute('PRAGMA foreign_keys=ON')
  with c:
   ensure_tables(c)
   buckets=c.execute('''SELECT sensor_id,(source_epoch/60)*60 AS minute FROM hws_direct_raw_sample
    WHERE finalized=0 AND source_epoch<? GROUP BY sensor_id,minute ORDER BY minute,sensor_id''',(cutoff,)).fetchall()
   if not buckets:return 0,0,0,0
   batch=c.execute('''INSERT INTO import_batch(source_system_id,source_path,source_sha256,selection_start,selection_end,started_at,status,message)
    VALUES(?,'meteobridge:template.cgi:v3.3',NULL,NULL,NULL,datetime('now'),'completed','Finalized buffered live minute aggregates')''',(source,)).lastrowid
   inserted=existing=conflicts=samples=0
   for sid,minute in buckets:
    rows=c.execute('SELECT source_epoch,value,quality_flags FROM hws_direct_raw_sample WHERE sensor_id=? AND finalized=0 AND source_epoch>=? AND source_epoch<? ORDER BY source_epoch',(sid,minute,minute+60)).fetchall()
    if not rows:continue
    code=code_by_sid[sid];value,mn,mx,mnts,mxts,flags=aggregate(code,rows);samples+=len(rows)
    cur=c.execute('''INSERT INTO sensor_observation(timestamp_utc,sensor_id,value,min_value,max_value,min_timestamp_utc,max_timestamp_utc,source_resolution_minutes,import_batch_id,quality_flags)
      VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(timestamp_utc,sensor_id) DO NOTHING''',(minute,sid,value,mn,mx,mnts,mxts,1,batch,flags))
    if cur.rowcount:inserted+=1
    else:
     existing+=1;old=c.execute('SELECT value FROM sensor_observation WHERE timestamp_utc=? AND sensor_id=?',(minute,sid)).fetchone()[0]
     if old is None or abs(old-value)>0.000001:
      conflicts+=1;c.execute('INSERT OR IGNORE INTO hws_direct_minute_conflict VALUES(?,?,?,?,?,?)',(minute,sid,old,value,len(rows),now.isoformat()))
    c.execute('UPDATE hws_direct_raw_sample SET finalized=1 WHERE sensor_id=? AND source_epoch>=? AND source_epoch<?',(sid,minute,minute+60))
    # Slow sensors (~66 s update period) leave a minute with no stamped reading; Meteobridge carries the last value forward, so do the same when the gap is short.
    prev=c.execute('SELECT source_epoch,value,quality_flags FROM hws_direct_raw_sample WHERE sensor_id=? AND source_epoch<? ORDER BY source_epoch DESC LIMIT 1',(sid,minute)).fetchone()
    if prev and minute-120<=prev[0]<minute-60 and rows[0][0]-prev[0]<=CARRY_MAX_SECONDS:
     cur=c.execute('''INSERT INTO sensor_observation(timestamp_utc,sensor_id,value,min_value,max_value,min_timestamp_utc,max_timestamp_utc,source_resolution_minutes,import_batch_id,quality_flags)
      VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(timestamp_utc,sensor_id) DO NOTHING''',(minute-60,sid,prev[1],prev[1],prev[1],prev[0],prev[0],1,batch,prev[2]|FLAG_LIVE_MINUTE))
     inserted+=cur.rowcount
   c.execute('UPDATE import_batch SET rows_read=?,rows_inserted=?,rows_rejected=? WHERE id=?',(samples,inserted,conflicts,batch))
   c.execute('DELETE FROM hws_direct_raw_sample WHERE finalized=1 AND source_epoch<?',(current-retention_days*86400,))
  return inserted,existing,conflicts,samples
 finally:c.close()
RETRY_DELAYS=(2,5,10)
def fetch_retry(rows,base,env,timeout,sleep=time.sleep,deadline=None):
 """Meteobridge answers 504 under load; retry transient failures so one slow reply does not lose the minute."""
 for attempt in range(len(RETRY_DELAYS)+1):
  try:return fetch(rows,base,env,timeout)
  except (urllib.error.URLError,TimeoutError,OSError) as exc:
   transient=not isinstance(exc,urllib.error.HTTPError) or exc.code in (408,429) or 500<=exc.code<600
   if not transient or attempt==len(RETRY_DELAYS) or (deadline is not None and time.monotonic()+RETRY_DELAYS[attempt]>=deadline):raise
   print(f'  station fetch failed ({exc}); retry {attempt+1}/{len(RETRY_DELAYS)} in {RETRY_DELAYS[attempt]}s',flush=True);sleep(RETRY_DELAYS[attempt])
def handle(_s,_f):
 global STOP;STOP=True
def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--env-file',type=Path,default=Path('/etc/weathercam/dashboard.env'));p.add_argument('--db',type=Path,default=Path('/mnt/weathercam/data/harpenden_weather.db'))
 p.add_argument('--all-sensors',action='store_true');p.add_argument('--commit',action='store_true');p.add_argument('--once',action='store_true')
 p.add_argument('--wittboy-rain-hour',action='store_true',help='Collect exact Meteobridge minute rain (Wittboy, Davis, Tempest) for the last completed UTC hour(s)')
 p.add_argument('--rain-hours',type=int,default=1,help='Completed hours to collect with --wittboy-rain-hour (default 1)')
 p.add_argument('--rain-at',help='Comma-separated UTC hours (e.g. 2026-11-30T16:00,2026-11-30T19:00) to collect instead of the last --rain-hours')
 p.add_argument('--interval',type=int,default=0);p.add_argument('--timeout',type=float,default=20);p.add_argument('--max-age',type=int,default=180)
 p.add_argument('--station',type=int,choices=(0,1,2));p.add_argument('--finalize-lag',type=int,default=1,help='Whole extra minutes to hold before finalizing')
 p.add_argument('--raw-retention-days',type=int,default=7)
 a=p.parse_args()
 if a.interval and (not a.commit or a.once):p.error('--interval requires --commit and cannot combine with --once')
 if a.interval and a.interval<30:p.error('interval must be at least 30 seconds')
 if a.wittboy_rain_hour and (a.all_sensors or a.station is not None or a.interval):p.error('--wittboy-rain-hour is a separate one-shot mode')
 if a.commit and not (a.all_sensors or a.wittboy_rain_hour):p.error('--commit requires --all-sensors or --wittboy-rain-hour')
 if not 1<=a.rain_hours<=2000:p.error('--rain-hours must be 1-2000')
 if not 0<=a.finalize_lag<=10 or not 1<=a.raw_retention_days<=90:p.error('invalid finalize/retention')
 env=config(a.env_file);base=endpoint(env.get('HWS_METEOBRIDGE_URL'));rows=M if a.all_sensors else PROBES
 if a.wittboy_rain_hour:return collect_rain(a,base,env)
 if a.station is not None:rows=[r for r in rows if r[0]==a.station]
 if a.commit:
  if not a.db.is_file():p.error('Destination DB not found')
  source,sensors=validate_db(a.db,rows);code_by_sid={sid:code for (st,code),sid in sensors.items()}
 signal.signal(signal.SIGINT,handle);signal.signal(signal.SIGTERM,handle)
 while not STOP:
  started=time.monotonic();now=dt.datetime.now(UTC);accepted=[];rejected=[];health={};derived={};daily={};battery=[]
  for station in sorted(set(r[0] for r in rows)):
   group=[r for r in rows if r[0]==station]
   try:
    response=fetch_retry(group,base,env,a.timeout,deadline=started+(a.interval or 60)-5);good,bad=parse(group,response,dt.datetime.now(UTC),a.max_age);accepted+=good;rejected+=bad
    if station==0:
     health=parse_health(response)
     derived=parse_optional_fields(response,DERIVED_FIELDS,'d')
     daily=parse_optional_fields(response,DAILY_FIELDS,'y');battery=battery_rows(response)
   except (urllib.error.URLError,TimeoutError,OSError,ValueError) as exc:rejected.append((f'station_{station}',f'request failed: {type(exc).__name__}'))
  print(f'{now.isoformat()} accepted={len(accepted)} rejected={len(rejected)} commit={a.commit}',flush=True)
  for st,code,epoch,value,flags,stamp in accepted:print(f'  station={st} {code:20} value={value:g} source_utc={stamp} epoch={epoch}',flush=True)
  if rejected:print('  rejected:',rejected[:20],flush=True)
  if a.commit:
   added,rawdup=stage(a.db,accepted,sensors,now);ins,exists,conf,samples=finalize(a.db,source,code_by_sid,dt.datetime.now(UTC),a.finalize_lag,a.raw_retention_days)
   health_written=write_health(a.db,health,dt.datetime.now(UTC));write_battery(a.db,battery,dt.datetime.now(UTC))
   derived_written,daily_written=write_derived_daily(a.db,derived,daily,dt.datetime.now(UTC))
   print(f'  raw_added={added} raw_duplicates={rawdup} finalized_samples={samples} minute_inserted={ins} existing_minutes={exists} minute_conflicts={conf} health_fields={health_written} derived_fields={derived_written} daily_fields={daily_written}',flush=True)
  if not a.interval:break
  wait=a.interval-(time.monotonic()-started)
  if wait>0:time.sleep(wait)
 return 0
if __name__=='__main__':
 try:sys.exit(main())
 except (ValueError,sqlite3.Error,OSError) as exc:print('ERROR:',exc,file=sys.stderr);sys.exit(1)
