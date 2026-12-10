#!/usr/bin/env python3
"""Create a schema-faithful, data-minimal SQLite v3 test clone.

Copies schema objects (tables, indexes, triggers, views), PRAGMA user_version,
and whitelisted reference rows. No historical observation rows are copied.
Source is opened read-only; output must not exist. Fails on FK violations.
"""
import argparse
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

REFERENCE_TABLES = ('weather_station', 'source_system', 'sensor', 'quality_flag')

def q(name):
    return '"' + name.replace('"', '""') + '"'

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, default=Path('/mnt/weathercam/data/harpenden_weather.db'))
    p.add_argument('--test-db', type=Path, default=Path('/mnt/weathercam/meteobridge-analysis/meteobridge_v3_full_schema_test.db'))
    args = p.parse_args()
    if not args.source.is_file(): p.error('Source database does not exist')
    if args.test_db.exists(): p.error('Destination exists; refusing to overwrite')
    if args.source.resolve() == args.test_db.resolve(): p.error('Source and test database must differ')
    uri = 'file:' + quote(str(args.source.resolve()), safe='/') + '?mode=ro'
    src = sqlite3.connect(uri, uri=True, timeout=30)
    dst = None
    try:
        version = src.execute('PRAGMA user_version').fetchone()[0]
        if version != 3: raise RuntimeError(f'Expected schema v3, found {version}')
        objects = src.execute("""SELECT type,name,tbl_name,sql FROM sqlite_master
          WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL
          ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1
                             WHEN 'view' THEN 2 WHEN 'trigger' THEN 3 END, name""").fetchall()
        tables = {name for typ,name,_,_ in objects if typ == 'table'}
        if not {'sensor','sensor_observation','source_system','import_batch','quality_flag'} <= tables:
            raise RuntimeError('Missing required schema v3 tables')
        if any(sql.lstrip().upper().startswith('CREATE VIRTUAL TABLE') for typ,_,_,sql in objects if typ == 'table'):
            raise RuntimeError('Virtual tables detected; cannot safely clone without explicit module support')
        # Use a read transaction for a consistent snapshot of metadata and catalogue.
        src.execute('BEGIN')
        dst = sqlite3.connect(args.test_db, timeout=30)
        dst.execute('PRAGMA foreign_keys=OFF')
        dst.execute('BEGIN')
        for typ,name,_,sql in objects:
            if typ == 'table': dst.execute(sql)
        copied = {}
        for table in REFERENCE_TABLES:
            if table not in tables: continue
            cols = [r[1] for r in src.execute('PRAGMA table_xinfo(' + q(table) + ')') if r[6] == 0]
            if not cols: continue
            columns = ','.join(q(col) for col in cols)
            insert = 'INSERT INTO ' + q(table) + '(' + columns + ') VALUES(' + ','.join('?' for _ in cols) + ')'
            count = 0
            for rows in iter(lambda: src.execute('SELECT '+columns+' FROM '+q(table)+' LIMIT 1000 OFFSET '+str(count)).fetchall(), []):
                dst.executemany(insert, rows)
                count += len(rows)
                if len(rows) < 1000: break
            copied[table] = count
        # Build indexes/views/triggers after reference data so no trigger side effects.
        for typ,name,_,sql in objects:
            if typ != 'table': dst.execute(sql)
        dst.execute(f'PRAGMA user_version={version}')
        dst.commit()
        dst.execute('PRAGMA foreign_keys=ON')
        violations = dst.execute('PRAGMA foreign_key_check').fetchall()
        if violations: raise RuntimeError('Foreign-key violations: '+repr(violations[:10]))
        integrity = dst.execute('PRAGMA integrity_check').fetchone()[0]
        if integrity != 'ok': raise RuntimeError('Integrity check failed: '+integrity)
        assert dst.execute('SELECT COUNT(*) FROM sensor_observation').fetchone()[0] == 0
        # Ensure every schema object survived creation.
        actual = {(r[0],r[1]) for r in dst.execute("SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        expected = {(typ,name) for typ,name,_,_ in objects}
        if actual != expected: raise RuntimeError('Schema mismatch: '+repr(expected-actual))
        print('Created:',args.test_db)
        print('Schema objects:',len(objects),'reference rows:',copied)
        print('Historical sensor observations: 0')
        print('integrity_check: ok; foreign_key_check: no violations')
        print('Production source opened read-only; no source modifications')
        return 0
    except Exception:
        if dst:
            dst.rollback()
            dst.close()
            dst = None
        args.test_db.unlink(missing_ok=True)
        raise
    finally:
        if dst: dst.close()
        src.close()

if __name__ == '__main__':
    try: sys.exit(main())
    except (sqlite3.Error, RuntimeError) as exc:
        print('ERROR:',exc,file=sys.stderr)
        sys.exit(1)
