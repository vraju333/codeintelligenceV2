"""Read-only, project-scoped file and direct Java regex evidence."""
import re
import subprocess
import json
import zlib
from pathlib import Path, PurePosixPath
from datetime import datetime, timezone

PATTERN = re.compile(r'\bPattern\s+(\w+)\s*=\s*Pattern\.compile\s*\(\s*("(?:\\.|[^"\\])*")\s*\)')

def bindings(source, attribute):
    # Preserve literal regexes, remove comments without touching quoted strings.
    source = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*[\s\S]*?\*/', lambda m: '' if m[0].startswith(('/',)) else m[0], source)
    getter = 'get' + attribute[0].upper() + attribute[1:]
    arg = r'(?:[\w$.]+\.)?(?:'+re.escape(getter)+r'\s*\(\s*\)|'+re.escape(attribute)+r')'
    return {name: value for name,value in PATTERN.findall(source) if re.search(r'\b'+re.escape(name)+r'\s*\.\s*matcher\s*\(\s*'+arg+r'\s*\)',source)}

def bounds(value):
    m = re.fullmatch(r'"\^\[A-Z\]\{(\d+)(?:,(\d+))?\}\$"', value or '')
    return (int(m[1]),int(m[2] or m[1])) if m else None

def parse_request(query):
    q=query.strip().rstrip('?.')
    page=re.search(r'\s+page\s+(\d+)$',q,re.I)
    if page: q=q[:page.start()]
    f=re.search(r'\b(?:commits?|history|changes)\s+(?:related to|for|of|in|touching|on)\s+[`\"\']?([\w./\\-]+\.java)[`\"\']?$',q,re.I)
    if f: return ('file',f[1],max(1,int(page[1])) if page else 1)
    m=re.search(r'\b(?:changed|change|changing)\s+([\w$]+)\s+validation\s+from\s+(?:exactly\s+)?(\d+)(?:\s*(?:-|–|to|or)\s*(\d+))?\s*(?:letters?)?\s+to\s+(?:exactly\s+)?(\d+)(?:\s*(?:-|–|or)\s*(\d+))?\s*letters?$',q,re.I)
    if m: return ('transition',m[1],(int(m[2]),int(m[3] or m[2])),(int(m[4]),int(m[5] or m[4])))
    m=re.search(r'\bcurrent\s+validation(?:\s+rule)?\s+(?:for|of)\s+([\w$]+)$',q,re.I)
    if m: return ('current',m[1])
    return None

def git(project,*args):
    return subprocess.check_output(['git','-C',str(project),*args],encoding='utf-8',errors='replace',timeout=25)

def current_rules(project,attribute):
    root=Path(project).resolve()
    paths=git(root,'ls-files','-z','--','*.java').split('\0')
    result=[]
    for path in sorted(set(paths)-{''}):
        if '/src/test/' in '/'+path: continue
        file=(root/path).resolve()
        if not file.is_relative_to(root) or not file.is_file(): continue
        source=file.read_text(encoding='utf-8',errors='replace')
        for constant,rule in bindings(source,attribute).items():
            result.append(dict(file=path,constant=constant,rule=rule,line=source[:source.find(rule)].count('\n')+1,scope='WORKING_TREE_TRACKED_SOURCE'))
    return result

def indexed_rows(project,target,mode):
    from database import engine
    from services.agent import compact_history_index as index
    from services.agent.history_index import location,refs
    key,snapshot=location(project),refs(project)
    index.ensure_schema()
    with engine.begin() as db:
        db.exec_driver_sql('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 1435))',(key,))
        if not index.current(db,key,snapshot): return None,[]
        base=' FROM ci_history_files f JOIN ci_history_commits c ON c.project_key=f.project_key AND c.sha=f.sha WHERE f.project_key=%s AND c.reachable'
        if mode=='file':
            target=target.replace('\\','/').removeprefix('./')
            paths=[r[0] for r in db.exec_driver_sql('SELECT DISTINCT f.path'+base,(key,))]
            if '/' not in target:
                tracked=[p for p in git(project,'ls-files','-z','--','*.java').split('\0') if PurePosixPath(p).name == target]
                if len(tracked)==1: target=tracked[0]
                elif len(tracked)>1: return sorted(tracked),[]
            paths=[p for p in paths if (p if '/' in target else PurePosixPath(p).name).casefold()==target.casefold()]
        else:
            # Candidate paths from historical attribute/accessor postings, plus current bindings.
            tokens=[target,'get'+target[0].upper()+target[1:],'set'+target[0].upper()+target[1:]]
            paths=set(r[0] for r in db.exec_driver_sql('SELECT DISTINCT f.path FROM ci_history_postings_v3 p JOIN ci_history_files f ON f.id=p.file_id JOIN ci_history_commits c ON c.project_key=f.project_key AND c.sha=f.sha WHERE f.project_key=%s AND c.reachable AND p.token=ANY(%s)',(key,tokens)))
            paths=sorted(p for p in paths if p.endswith('.java') and '/src/test/' not in '/'+p)
        if mode=='file' and len(paths)!=1: return paths,[]
        rows=list(db.exec_driver_sql('SELECT c.sha,c.subject,c.committed_epoch,f.path,f.payload'+base+' AND f.path=ANY(%s) ORDER BY c.committed_epoch DESC,c.sha,f.path',(key,list(paths)))) if paths else []
    if refs(project)!=snapshot: return None,[]
    return paths,rows

def answer(query,project,request=None):
    request=request or parse_request(query)
    if not request or not project: return None
    mode,target,*args=request
    result=dict(query=query,source='JAVA_'+mode.upper()+'_EVIDENCE',status='NOT_FOUND',execution_verified=False,answer='',evidence_warnings=[])
    try:
        if mode=='current':
            rules=current_rules(project,target)
            result.update(attribute=target,current_rules=rules,current_validation_verified=bool(rules),scope='DIRECT_REGEX_IN_TRACKED_WORKING_TREE',status='FOUND' if rules else 'NOT_FOUND')
            result['answer']='\n'.join(f"Current source: {r['file']}:{r['line']} — {r['constant']} = {r['rule']}" for r in rules) or 'No direct supported regex binding found; current rule not established.'
            return result
        paths,rows=indexed_rows(project,target,mode)
        if paths is None: return dict(result,status='INDEX_REQUIRED',answer='Sync Project before querying historical evidence.')
        if mode=='file' and len(paths)>1: return dict(result,status='AMBIGUOUS',candidate_paths=paths,answer='Specify the full relative Java file path.')
        commits=[]
        for sha,subject,stamp,path,payload in rows:
            changes=json.loads(zlib.decompress(payload))
            item=dict(sha=sha,subject=subject,committed_at=datetime.fromtimestamp(stamp,timezone.utc).isoformat() if stamp else None,changed_files=[path])
            if mode=='file':
                item['java_files']=[dict(file=path,diff_lines=[line for _,line in changes[:100]],truncated=len(changes)>100)]
            else:
                # Only inspect commits with regex-related changed lines; verify both revisions.
                if not any('Pattern' in line or '[A-Z]' in line for _,line in changes): continue
                try:
                    parents=git(project,'rev-list','--parents','-n','1',sha).split()
                    if len(parents)==1: continue  # root is an addition, not a transition
                    if len(parents)!=2: continue  # non-merge scope
                    parent=parents[1]
                    old=bindings(git(project,'show',parent+':'+path),target)
                    new=bindings(git(project,'show',sha+':'+path),target)
                except subprocess.CalledProcessError:
                    result['evidence_warnings'].append('Could not compare parent/file at '+sha); continue
                matches=[dict(constant=k,before=v,after=new[k],file=path) for k,v in old.items() if k in new and (args[0] is None or bounds(v)==args[0]) and bounds(v)!=bounds(new[k]) and bounds(new[k])==args[1]]
                if not matches: continue
                item['semantic_changes']=matches
            commits.append(item)
        page=args[0] if mode=='file' else 1
        total=len({c['sha'] for c in commits})
        # Group multiple file matches in a single commit.
        grouped={}
        for c in commits:
            if c['sha'] not in grouped: grouped[c['sha']]=c
            else:
                g=grouped[c['sha']]; g['changed_files'].extend(c['changed_files']); g.setdefault('semantic_changes',[]).extend(c.get('semantic_changes',[]))
        selected=list(grouped.values())[(page-1)*50:page*50]
        if mode == 'file' and selected:
            # One bounded Git call for metadata on the displayed page only.
            try:
                raw = git(project, 'show', '-s', '--no-patch', '--format=%H%x00%an%x00%aI%x00%cn%x00%cI', *[c['sha'] for c in selected])
                metadata = {}
                for line in raw.splitlines():
                    fields = line.split('\0')
                    if len(fields) == 5:
                        metadata[fields[0]] = dict(author=fields[1], authored_at=fields[2], committer=fields[3], committed_at=fields[4])
                for c in selected:
                    c.update(metadata.get(c['sha'], {}))
            except (OSError, subprocess.SubprocessError):
                result['evidence_warnings'].append('Commit author metadata unavailable.')
        result.update(status='PARTIAL_MATCH' if result['evidence_warnings'] else 'FOUND' if total else 'NOT_FOUND',git_commit_evidence={'GIT':{'commits':selected}},git_commits=selected,pagination=dict(page=page,page_size=50,total_commits=total,has_next=page*50<total),scope='INDEXED_REACHABLE_NON_MERGE_CHANGED_FILES')
        result['answer']='\n'.join(f"{c['sha']} — {c['subject']}\n"+'\n'.join(c['changed_files'])+''.join(f"\n{s['constant']}: {s['before']} -> {s['after']}" for s in c.get('semantic_changes',[])) for c in selected) or 'No matching evidence in supported scope.'
        return result
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        return dict(result,status='SEARCH_INCOMPLETE',answer='Evidence retrieval incomplete: '+type(exc).__name__)
