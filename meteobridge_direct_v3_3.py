#!/usr/bin/env python3
"""Harpenden direct Meteobridge -> SQLite v3.3 minute aggregator.

Stages exact-second physical samples durably, then finalizes closed UTC minutes
into sensor_observation. Arithmetic sensors use mean/min/max; direction uses a
circular mean; lightning event/counter fields use latest sample. Rain total
sum1 remains diagnostic-only pending window-alignment validation.

Default is one read-only probe. Database writes require --all-sensors --commit.
"""
import argparse, base64, datetime as dt, json, math, os, re, signal, sqlite3, sys, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path
UTC=dt.timezone.utc
STOP=False
FLAG_WIND=1048576
FLAG_ENERGY=2097152
FLAG_DISTANCE=4194304
FLAG_LIVE_MINUTE=67108864
RAIN_TOTAL_CODES={'rain0total','rain1!0total','rain1!1total','rain2!0total'}
DIRECTION_CODES={'wind0dir','wind1dir','wind2!0dir'}
LATEST_CODES={'lgt1!0dist','lgt1!0energy','lgt1!0total','lgt2!0dist','lgt2!0energy','lgt2!0total'}
M=[]
def add(st,code,physical,unit,lo,hi,flags=0):M.append((st,code,physical,unit,lo,hi,flags))
for code,physical,unit,lo,hi in [
 ('th0temp','th0!0temp','c',-60,60),('th0hum','th0!0hum','percent',0,100),('thb0temp','thb0!0temp','c',-60,60),
 ('thb0press','thb0!0press','hpa',800,1150),('thb0seapress','thb0!0seapress','hpa',800,1150),
 ('rain0rate','rain0!0rate','mmh',0,500),('rain0total','rain0!0total','mm',0,500),
 ('wind0wind','wind0!0wind','mph',0,250),('wind0avgwind','wind0!0avgwind','mph',0,250),('wind0dir','wind0!0dir','degree',0,360),
 ('sol0rad','sol0!0rad','wm2',0,1800),('uv0index','uv0!0index','index',0,20),
 ('t3temp','t3temp','c',-60,60),('th10temp','th10temp','c',-60,60),('th10hum','th10hum','cbar',0,200),('th11temp','th11temp','c',-60,60)]:add(0,code,physical,unit,lo,hi)
for code,unit,lo,hi,flag in [
 ('th1!0temp','c',-60,60,0),('th1!0hum','percent',0,100,0),('thb1!0temp','c',-60,60,0),('thb1!0hum','percent',0,100,0),
 ('thb1!0press','hpa',800,1150,0),('thb1!0seapress','hpa',800,1150,0),('rain1!0rate','mmh',0,500,0),('rain1!0total','mm',0,500,0),
 ('rain1!1rate','mmh',0,500,0),('rain1!1total','mm',0,500,0),('sol1!0rad','wm2',0,1800,0),('uv1!0index','index',0,20,0),
 ('wind1wind','mph',0,250,FLAG_WIND),('wind1avgwind','mph',0,250,FLAG_WIND),('wind1dir','degree',0,360,FLAG_WIND),
 ('lgt1!0dist','km',0,40,0),('lgt1!0energy','raw',0,1e12,FLAG_ENERGY),('lgt1!0total','count',0,100000,0)]:add(1,code,code,unit,lo,hi,flag)
for code,unit,lo,hi,flag in [
 ('th2!0temp','c',-60,60,0),('th2!0hum','percent',0,100,0),('thb2!0temp','c',-60,60,0),('thb2!0hum','percent',0,100,0),
 ('thb2!0press','hpa',800,1150,0),('thb2!0seapress','hpa',800,1150,0),('rain2!0rate','mmh',0,500,0),('rain2!0total','mm',0,500,0),
 ('wind2!0wind','mph',0,250,0),('wind2!0avgwind','mph',0,250,0),('wind2!0dir','degree',0,360,0),
 ('sol2!0rad','wm2',0,1800,0),('uv2!0index','index',0,20,0),('lgt2!0dist','km',0,100,FLAG_DISTANCE),
 ('lgt2!0energy','raw',0,1e12,FLAG_ENERGY),('lgt2!0total','count',0,100000,0)]:add(2,code,code,unit,lo,hi,flag)
assert len(M)==50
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
 template=';'.join(f'{k}=[{e}]' for k,e in fields);url=base+'?template='+urllib.parse.quote(template,safe='')
 headers={'User-Agent':'HWS-Meteobridge-v3.3/1'};password=env.get('HWS_METEOBRIDGE_PASSWORD','')
 if password:
  user=env.get('HWS_METEOBRIDGE_USER','meteobridge');headers['Authorization']='Basic '+base64.b64encode(f'{user}:{password}'.encode()).decode()
 with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=timeout) as response:
  raw=response.read(65537)
  if len(raw)>65536:raise ValueError('Response exceeded 64KiB')
 values={}
 for part in raw.decode('utf-8','replace').replace('\n',';').split(';'):
  k,sep,v=part.partition('=')
  if sep:values[k.strip()]=v.strip()
 return values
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
   c.execute('UPDATE import_batch SET rows_read=?,rows_inserted=?,rows_rejected=? WHERE id=?',(samples,inserted,conflicts,batch))
   c.execute('DELETE FROM hws_direct_raw_sample WHERE finalized=1 AND source_epoch<?',(current-retention_days*86400,))
  return inserted,existing,conflicts,samples
 finally:c.close()
def handle(_s,_f):
 global STOP;STOP=True
def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--env-file',type=Path,default=Path('/etc/weathercam/dashboard.env'));p.add_argument('--db',type=Path,default=Path('/mnt/weathercam/data/harpenden_weather.db'))
 p.add_argument('--all-sensors',action='store_true');p.add_argument('--commit',action='store_true');p.add_argument('--once',action='store_true')
 p.add_argument('--interval',type=int,default=0);p.add_argument('--timeout',type=float,default=20);p.add_argument('--max-age',type=int,default=180)
 p.add_argument('--station',type=int,choices=(0,1,2));p.add_argument('--finalize-lag',type=int,default=1,help='Whole extra minutes to hold before finalizing')
 p.add_argument('--raw-retention-days',type=int,default=7)
 a=p.parse_args()
 if a.interval and (not a.commit or a.once):p.error('--interval requires --commit and cannot combine with --once')
 if a.interval and a.interval<30:p.error('interval must be at least 30 seconds')
 if a.commit and not a.all_sensors:p.error('--commit requires --all-sensors')
 if not 0<=a.finalize_lag<=10 or not 1<=a.raw_retention_days<=90:p.error('invalid finalize/retention')
 env=config(a.env_file);base=endpoint(env.get('HWS_METEOBRIDGE_URL'));rows=M if a.all_sensors else PROBES
 if a.station is not None:rows=[r for r in rows if r[0]==a.station]
 if a.commit:
  if not a.db.is_file():p.error('Destination DB not found')
  source,sensors=validate_db(a.db,rows);code_by_sid={sid:code for (st,code),sid in sensors.items()}
 signal.signal(signal.SIGINT,handle);signal.signal(signal.SIGTERM,handle)
 while not STOP:
  started=time.monotonic();now=dt.datetime.now(UTC);accepted=[];rejected=[]
  for station in sorted(set(r[0] for r in rows)):
   group=[r for r in rows if r[0]==station]
   try:
    good,bad=parse(group,fetch(group,base,env,a.timeout),dt.datetime.now(UTC),a.max_age);accepted+=good;rejected+=bad
   except (urllib.error.URLError,TimeoutError,OSError,ValueError) as exc:rejected.append((f'station_{station}',f'request failed: {type(exc).__name__}'))
  print(f'{now.isoformat()} accepted={len(accepted)} rejected={len(rejected)} commit={a.commit}',flush=True)
  for st,code,epoch,value,flags,stamp in accepted:print(f'  station={st} {code:20} value={value:g} source_utc={stamp} epoch={epoch}',flush=True)
  if rejected:print('  rejected:',rejected[:20],flush=True)
  if a.commit:
   added,rawdup=stage(a.db,accepted,sensors,now);ins,exists,conf,samples=finalize(a.db,source,code_by_sid,dt.datetime.now(UTC),a.finalize_lag,a.raw_retention_days)
   print(f'  raw_added={added} raw_duplicates={rawdup} finalized_samples={samples} minute_inserted={ins} existing_minutes={exists} minute_conflicts={conf}',flush=True)
  if not a.interval:break
  wait=a.interval-(time.monotonic()-started)
  if wait>0:time.sleep(wait)
 return 0
if __name__=='__main__':
 try:sys.exit(main())
 except (ValueError,sqlite3.Error,OSError) as exc:print('ERROR:',exc,file=sys.stderr);sys.exit(1)
