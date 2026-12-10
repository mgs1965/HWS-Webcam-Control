#!/usr/bin/env python3
"""Create a SMALL disposable v3-compatible collector test DB from live catalogue.
Reads production in SQLite mode=ro. Does not copy weather observations.
Refuses to overwrite an existing test DB.
"""
import argparse
import sqlite3
from pathlib import Path
from urllib.parse import quote

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,default=Path('/mnt/weathercam/data/harpenden_weather.db'))
    p.add_argument('--test-db',type=Path,default=Path('/mnt/weathercam/meteobridge-analysis/meteobridge_v3_disposable_test.db'))
    a=p.parse_args()
    if not a.source.is_file():p.error('Production source not found')
    if a.test_db.exists():p.error('Test DB already exists; refusing to overwrite')
    if a.source.resolve()==a.test_db.resolve():p.error('Source and test DB must differ')
    uri='file:'+quote(str(a.source.resolve()),safe='/')+'?mode=ro'
    src=sqlite3.connect(uri,uri=True)
    try:
        if src.execute('PRAGMA user_version').fetchone()[0]!=3:raise ValueError('Production schema is not v3')
        sources=src.execute('SELECT id,code FROM source_system').fetchall()
        sensors=src.execute('SELECT id,station_id,code FROM sensor').fetchall()
        if not any(code=='METEOBRIDGE_LIVE' for _,code in sources):raise ValueError('Live source missing')
        if len(sensors)<49:raise ValueError('Expected at least 49 sensor definitions')
    finally:src.close()
    # Open only after validations. No production writes.
    dst=sqlite3.connect(a.test_db)
    try:
        dst.executescript('''
        PRAGMA user_version=3;
        CREATE TABLE source_system(id INTEGER PRIMARY KEY,code TEXT UNIQUE NOT NULL);
        CREATE TABLE sensor(id INTEGER PRIMARY KEY,station_id INTEGER NOT NULL,code TEXT NOT NULL,
          UNIQUE(station_id,code));
        CREATE TABLE quality_flag(bit INTEGER PRIMARY KEY,code TEXT UNIQUE NOT NULL,description TEXT);
        CREATE TABLE import_batch(id INTEGER PRIMARY KEY,source_system_id INTEGER NOT NULL,
          source_path TEXT,source_sha256 TEXT,selection_start TEXT,selection_end TEXT,
          started_at TEXT,status TEXT,message TEXT,
          rows_read INTEGER DEFAULT 0,rows_inserted INTEGER DEFAULT 0,rows_rejected INTEGER DEFAULT 0);
        CREATE TABLE sensor_observation(timestamp_utc INTEGER NOT NULL,sensor_id INTEGER NOT NULL,
          value REAL,min_value REAL,max_value REAL,min_timestamp_utc INTEGER,max_timestamp_utc INTEGER,
          source_resolution_minutes INTEGER,import_batch_id INTEGER,quality_flags INTEGER NOT NULL DEFAULT 0,
          UNIQUE(timestamp_utc,sensor_id));
        ''')
        dst.executemany('INSERT INTO source_system(id,code) VALUES(?,?)',sources)
        dst.executemany('INSERT INTO sensor(id,station_id,code) VALUES(?,?,?)',sensors)
        dst.commit()
        print('Created disposable collector-test DB:',a.test_db)
        print('Sensor catalogue entries:',len(sensors),'weather observations:',0)
        print('This is a minimal compatibility test, NOT a full clone of production v3 schema.')
    except Exception:
        dst.close()
        a.test_db.unlink(missing_ok=True)
        raise
    finally:
        dst.close()
if __name__=='__main__':main()
