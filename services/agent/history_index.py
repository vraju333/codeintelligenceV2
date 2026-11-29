"""Local, incremental Git evidence index. Run offline with python -m services.agent.history_index PROJECT."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import subprocess

EXT = ('*.java','*.scala','*.py','*.kt')
TOKEN = re.compile(r'[\w$]+')
KEY = re.compile(r'\b[A-Z][A-Z0-9_]*-\d+\b')


def git(project, *args):
    return subprocess.check_output(['git','-C',str(project),*args], encoding='utf-8', errors='replace', timeout=120)


def location(project):
    root = os.path.normcase(str(Path(project).resolve()))
    folder = Path(os.environ.get('CODEINTELLIGENCE_HISTORY_DIR', str(Path.home()/'.codeintelligence'/'history')))
    return folder / (hashlib.sha256(root.encode()).hexdigest()+'.sqlite3')


def refs(project):
    return git(project,'for-each-ref','--format=%(objectname) %(refname)') + git(project,'rev-parse','HEAD')


def parse(diff):
    path = None; hunk = ''
    for line in diff.splitlines():
        if line.startswith('diff --git '): path = None
        elif line.startswith(('--- a/','+++ b/')): path = line[6:]
        elif line.startswith('@@'): hunk = line
        elif path and line.startswith(('+','-')):
            yield path,hunk,line


def build(project):
    target = location(project); target.parent.mkdir(parents=True,exist_ok=True)
    snapshot = refs(project)
    with sqlite3.connect(target,timeout=30) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''CREATE TABLE IF NOT EXISTS commits(sha TEXT PRIMARY KEY, subject TEXT, reachable INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS evidence(id INTEGER PRIMARY KEY, sha TEXT, path TEXT, hunk TEXT, line TEXT);
        CREATE TABLE IF NOT EXISTS tokens(token TEXT, evidence_id INTEGER, PRIMARY KEY(token,evidence_id)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);
        CREATE INDEX IF NOT EXISTS evidence_sha ON evidence(sha);''')
        db.execute("INSERT OR REPLACE INTO meta VALUES('complete','0')"); db.commit()
        records = git(project,'log','--all','HEAD','--no-merges','--format=%H%x09%s').splitlines()
        db.execute('UPDATE commits SET reachable=0'); db.commit()
        for i, record in enumerate(records):
            sha, sep, subject = record.partition('\t')
            if not sep or not KEY.search(subject): continue
            if db.execute('SELECT 1 FROM commits WHERE sha=?',(sha,)).fetchone():
                db.execute('UPDATE commits SET reachable=1 WHERE sha=?',(sha,))
            else:
                diff = git(project,'show','--format=','--no-ext-diff','--no-renames','--unified=0',sha,'--',*EXT)
                for path,hunk,line in parse(diff):
                    # Include owning filename so class body edits need not repeat class name.
                    tokens = set(TOKEN.findall(line[1:])) | {Path(path).stem}
                    eid = db.execute('INSERT INTO evidence(sha,path,hunk,line) VALUES(?,?,?,?)',(sha,path,hunk,line)).lastrowid
                    db.executemany('INSERT INTO tokens VALUES(?,?)',((t,eid) for t in tokens))
                db.execute('INSERT INTO commits VALUES(?,?,1)',(sha,subject))
            if i % 100 == 0:
                db.commit(); print(f'Examined {i+1}/{len(records)} commits',flush=True)
        if refs(project) != snapshot: raise RuntimeError('Git refs changed during indexing; rerun to finish.')
        db.execute("INSERT OR REPLACE INTO meta VALUES('refs',?)",(snapshot,))
        db.execute("INSERT OR REPLACE INTO meta VALUES('complete','1')"); db.commit()
    print('Index ready:',target)


if __name__ == '__main__':
    p=argparse.ArgumentParser(); p.add_argument('project'); build(p.parse_args().project)
