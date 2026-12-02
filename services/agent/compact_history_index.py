"""Opt-in compact historical index; legacy index remains untouched."""
import argparse
import json
import os
import sqlite3
import zlib
from pathlib import Path
from services.agent.history_index import location, refs, git, parse, TOKEN, KEY, EXT


def compact_location(project):
    return location(project).with_suffix('.compact.sqlite3')


def selected_location(project):
    return compact_location(project) if os.environ.get('CODEINTELLIGENCE_COMPACT_HISTORY', '1') == '1' else location(project)


def matching_rows(db, token):
    if dict(db.execute('SELECT key,value FROM meta')).get('format') != 'compact-v1':
        yield from db.execute('SELECT c.sha,c.subject,e.path,e.hunk,e.line FROM tokens t JOIN evidence e ON e.id=t.evidence_id JOIN commits c ON c.sha=e.sha WHERE t.token=? AND c.reachable=1 ORDER BY c.rowid', (token,))
        return
    for sha, subject, path, payload in db.execute('SELECT c.sha,c.subject,f.path,f.payload FROM postings p JOIN files f ON f.id=p.file_id JOIN commits c ON c.sha=f.sha WHERE p.token=? AND c.reachable=1 ORDER BY c.rowid,f.id', (token,)):
        owner = Path(path).stem
        for hunk, line in json.loads(zlib.decompress(payload)):
            if token == owner or token in TOKEN.findall(line[1:]):
                yield sha, subject, path, hunk, line


def build(project):
    target = compact_location(project)
    target.parent.mkdir(parents=True, exist_ok=True)
    snapshot = refs(project)
    with sqlite3.connect(target, timeout=30) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''CREATE TABLE IF NOT EXISTS commits(sha TEXT PRIMARY KEY,subject TEXT,reachable INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,sha TEXT,path TEXT,payload BLOB);
        CREATE TABLE IF NOT EXISTS postings(token TEXT,file_id INTEGER,PRIMARY KEY(token,file_id)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);''')
        db.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)', [('complete','0'),('format','compact-v1')]); db.commit()
        records = git(project,'log','--all','HEAD','--no-merges','--format=%H%x09%s').splitlines()
        db.execute('UPDATE commits SET reachable=0'); db.commit()
        for i, record in enumerate(records):
            sha, sep, subject = record.partition('\t')
            if not sep or not KEY.search(subject): continue
            if db.execute('SELECT 1 FROM commits WHERE sha=?',(sha,)).fetchone():
                db.execute('UPDATE commits SET reachable=1 WHERE sha=?',(sha,))
            else:
                diff = git(project,'show','--format=','--no-ext-diff','--no-renames','--unified=0',sha,'--',*EXT)
                groups = {}
                for path,hunk,line in parse(diff):
                    groups.setdefault(path,[]).append((hunk,line))
                for path, lines in groups.items():
                    tokens = {Path(path).stem}
                    for _,line in lines: tokens.update(TOKEN.findall(line[1:]))
                    payload = zlib.compress(json.dumps(lines,ensure_ascii=False,separators=(',',':')).encode('utf-8'))
                    fid = db.execute('INSERT INTO files(sha,path,payload) VALUES(?,?,?)',(sha,path,payload)).lastrowid
                    db.executemany('INSERT INTO postings VALUES(?,?)',((t,fid) for t in sorted(tokens)))
                db.execute('INSERT INTO commits VALUES(?,?,1)',(sha,subject))
            if i % 100 == 0:
                db.commit(); print(f'Examined {i+1}/{len(records)} commits',flush=True)
        if refs(project)!=snapshot: raise RuntimeError('Git refs changed during indexing; rerun.')
        db.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',[('refs',snapshot),('complete','1')]); db.commit()
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    print('Compact index ready:',target, 'bytes:',target.stat().st_size)


if __name__ == '__main__':
    p=argparse.ArgumentParser(); p.add_argument('project'); build(p.parse_args().project)
