"""Bounded live Java source analysis. No LLM, no compiler-resolution claims."""
from pathlib import Path
import os, re, time, hashlib
from collections import defaultdict, OrderedDict
from threading import RLock

_CACHE = OrderedDict()
_LOCK = RLock()
_MAX_BYTES = 256 * 1024 * 1024
_CACHE_BYTES = 0

def cached_source(p):
    global _CACHE_BYTES
    st = p.stat()
    key = str(p)
    stamp = (st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    with _LOCK:
        old = _CACHE.get(key)
        if old and old[0] == stamp:
            _CACHE.move_to_end(key)
            return old[1], True
    src = p.read_text(encoding="utf-8")
    size = len(src) * 4
    with _LOCK:
        old = _CACHE.pop(key, None)
        if old: _CACHE_BYTES -= old[2]
        _CACHE[key] = (stamp, src, size)
        _CACHE_BYTES += size
        while _CACHE_BYTES > _MAX_BYTES and _CACHE:
            _, entry = _CACHE.popitem(last=False)
            _CACHE_BYTES -= entry[2]
    return src, False
from services.agent.code_understanding_service import _masked, METHOD
from services.agent.large_repo_attribute_impact import _attribute_from_query

# Keep the established lexical declaration grammar, but skip masked blank
# lines before invoking it and pair braces once rather than per declaration.
_HEADER_START = re.compile(r'(?m)^[ \t]*(?=[A-Za-z_$@<])')

def methods(source, masked=None):
    masked = _masked(source) if masked is None else masked
    stack = []; ends = {}
    for b in re.finditer(r'[{}]', masked):
        if b.group() == '{': stack.append(b.start())
        elif stack: ends[stack.pop()] = b.end()
    last_opening = -1
    for start in _HEADER_START.finditer(masked):
        a = start.start()
        if a <= last_opening: continue
        # Bound regex work to a declaration-sized window.
        match = METHOD.match(masked, a, min(len(masked), a+4096))
        if not match or match.group(1) in KEYWORDS: continue
        opening = match.end()-1
        if opening not in ends: continue
        last_opening = opening
        yield dict(name=match.group(1), start=a, end=ends[opening],
                   signature=source[a:opening].strip())


SKIP={'.git','.gradle','.idea','build','target','out','.venv','venv','node_modules','__pycache__'}
QUAL=re.compile(r'\b([A-Z][\w$]*)\.([a-zA-Z_$][\w$]*)\s*\(')
FILE=re.compile(r'\b([A-Za-z_$][\w$]*)\s*\([^()]*\)\s+method\s+in\s+([A-Z][\w$]*)\.java\b',re.I)
CALL=re.compile(r'\b([A-Za-z_$][\w$]*)\s*\(')
KEYWORDS={'if','for','while','switch','catch','return','throw','new','synchronized','assert','super','this','try'}
ROLE=re.compile(r'@(?:org\.springframework\.(?:stereotype|web\.bind\.annotation)\.)?(Controller|RestController|Service|Repository)\b(?:\s*\([^{};]*?\))?\s*(?:@[\w.]+(?:\([^{};]*?\))?\s*)*(?:(?:public|protected|private|abstract|final|static|sealed|non-sealed)\s+)*(?:class|interface|record)\s+([\w$]+)')

def files(root):
    # DirEntry type checks reuse directory enumeration metadata on Windows.
    stack=[root]
    while stack:
        base=stack.pop()
        with os.scandir(base) as entries:
            entries=sorted(entries,key=lambda e:e.name)
        dirs=[]
        for e in entries:
            if e.is_symlink() or getattr(e, 'is_junction', lambda: False)(): continue
            if e.name.endswith('.java') and e.is_file(follow_symlinks=False):
                yield Path(e.path)
            elif e.name not in SKIP and e.is_dir(follow_symlinks=False):
                dirs.append(Path(e.path))
        stack.extend(reversed(dirs))

# A short-lived inventory snapshot avoids repeated full directory walks.
# Existing source files are still checked for edits on every read.
_INVENTORIES = OrderedDict()
_INVENTORY_LOCK = RLock()

def inventory(root, budget):
    with _INVENTORY_LOCK:
        cached = _INVENTORIES.get(root)
        if cached and time.monotonic() - cached[0] < 60:
            _INVENTORIES.move_to_end(root)
            return cached[1], False, 0, True
        start = time.monotonic()
        paths = []
        try:
            for p in files(root):
                paths.append(p)
                if len(paths) > 50000 or time.monotonic()-start > budget:
                    return paths, True, 0, False
        except OSError:
            return paths, True, 1, False
        _INVENTORIES[root] = (time.monotonic(), paths)
        while len(_INVENTORIES) > 4:
            _INVENTORIES.popitem(last=False)
        return paths, False, 0, False

def production_source(p,root):
    parts=tuple(x.lower() for x in p.relative_to(root).parts[:-1])
    if any(re.search(r'(?:^|[-_])(?:docs?|documentation|examples?|samples?|demos?|snippets?|testfixtures|tests?|jmh)(?:$|[-_])',x) for x in parts):
        return False
    return any(parts[i:i+3]==('src','main','java') for i in range(len(parts)-2))

def answer(query, project_path, *, threshold=1500, budget=12):
    if not project_path: return None
    q=query.lower(); target=QUAL.search(query); alt=FILE.search(query)
    architecture=all(x in q for x in ('controllers','services','repositories')) and 'identify' in q
    attr=None if target or alt else _attribute_from_query(query)
    if not (architecture or attr or target or alt): return None
    if re.search(r'\b(?:jira|mapping|baseline|release|historical|git history)\b',q): return None
    if (target or alt) and not re.search(r'\b(?:trace|impact|callers?|callees?|regression|flow|dependencies|source evidence)\b',q): return None
    root=Path(project_path).expanduser().resolve()
    if not root.is_dir(): return None
    start=time.monotonic(); paths=[]; limited=False; skipped=0
    # Exact class lookup first for method queries; avoid reading unrelated sources.
    cls, method=target.groups() if target else (alt.group(2),alt.group(1)) if alt else (None,None)
    paths, limited, skipped, inventory_hit = inventory(root, budget)
    if len(paths)<=threshold: return None
    rows=defaultdict(list); counts=defaultdict(int); scanned=0; cache_hits=0
    def add(group,p,src,offset,**extra):
        counts[group]+=1
        if len(rows[group])>=160: return
        line=src.count('\n',0,offset)+1
        begin=src.rfind('\n',0,offset)+1; end=src.find('\n',offset)
        rows[group].append(dict(file=p.relative_to(root).as_posix(),line=line,statement=src[begin:end if end>=0 else len(src)].strip(),**extra))
    def read(p):
        nonlocal skipped,scanned,cache_hits
        try:
            if p.stat().st_size>2000000: skipped+=1; return None
            s, hit=cached_source(p); scanned+=1; cache_hits+=int(hit); return s
        except (OSError,UnicodeError): skipped+=1; return None
    token=re.compile(r'(?<![\w$])'+re.escape(attr or method or '')+r'(?![\w$])')
    # Resolve declarations first; a missing method never launches global call expansion.
    if method:
        for p in paths:
            if p.name != cls + ".java": continue
            s=read(p)
            if s is None: continue
            if not token.search(s): continue
            masked_target = _masked(s)
            if not token.search(masked_target): continue
            for m in methods(s, masked_target):
                if m['name']!=method: continue
                decl = re.search(r'\b'+re.escape(method)+r'\s*\(', masked_target[m['start']:m['end']])
                add('declarations',p,s,m['start']+(decl.start() if decl else 0),class_name=cls,method=method,signature=m['signature'])
                body=masked_target[m['start']:m['end']]; off=body.find('{')+1
                for c in CALL.finditer(body,off):
                    if c.group(1) not in KEYWORDS: add('outgoing_calls',p,s,m['start']+c.start(),method=c.group(1),kind='SYNTACTIC_CALL_CANDIDATE')
                a=re.search(r'\b(?:the\s+)?([\w$]+)\s+parameter\b',query,re.I)
                if a:
                    signature = masked_target[m['start']:m['start']+off-1]
                    formal = bool(re.search(r'\b'+re.escape(a.group(1))+r'\s*(?:,|\))', signature))
                    for x in re.finditer(r'\b'+re.escape(a.group(1))+r'\b',body[off:]):
                        pos=off+x.start(); tail=body[off+x.end():]
                        kind='WRITE_CANDIDATE' if re.match(r'\s*=(?!=)',tail) else 'READ_CANDIDATE'
                        add('parameter_references',p,s,m['start']+pos,attribute=a.group(1),kind=kind, formal_parameter_candidate=formal, variable_scope='FORMAL_PARAMETER_CANDIDATE' if formal else 'NON_FORMAL_REFERENCE')
                    for c in re.finditer(r'\b([\w$]+)\s*\(([^();{}]*)\)',body[off:]):
                        if c.group(1) in KEYWORDS: continue
                        for i,arg in enumerate(c.group(2).split(',')):
                            if arg.strip()==a.group(1):
                                add('parameter_argument_candidates',p,s,m['start']+off+c.start(),attribute=a.group(1),callee=c.group(1),argument_index=i,formal_parameter_candidate=formal,variable_scope='FORMAL_PARAMETER_CANDIDATE' if formal else 'NON_FORMAL_REFERENCE',kind='DIRECT_ARGUMENT_NOT_RESOLVED')
        if not rows['declarations']:
            response=result(root,query,rows,counts,scanned,skipped,limited,'SYMBOL_NOT_FOUND_IN_SEARCH' if not limited and not skipped and any(p.name == cls + ".java" for p in paths) else 'PARTIAL_SOURCE_EVIDENCE',cls,method,attr)
            response.update(analysis_elapsed_ms=round((time.monotonic()-start)*1000),source_cache_hits=cache_hits,inventory_cache_hit=inventory_hit, inventory_max_age_seconds=60, search_scope='Matching Java filenames in inventory snapshot; concrete method bodies only')
            return response
    if architecture:
        # Representative bounded architecture scan, not a full repository census.
        # Prioritize conventional role filenames, then other production sources.
        paths = [p for p in paths if production_source(p, root)]
        paths.sort(key=lambda p: (not p.stem.endswith(('Controller','Service','Repository','Handler','Factory')), str(p)))
    for p in paths:
        if time.monotonic()-start> (min(budget, 7) if architecture else budget): limited=True; break
        test=any(x in p.relative_to(root).parts for x in ('test','tests','testFixtures','jmh'))
        if architecture and not production_source(p,root): continue
        s=read(p)
        if s is None: continue
        if architecture:
            # Framework contracts are distinct from application stereotypes.
            if p.stem.endswith(('Controller','Handler','Factory','Repository','Service')):
                declaration = re.search(r'\b(?:class|interface|record)\s+' + re.escape(p.stem) + r'\b', _masked(s))
                if declaration:
                    add('architecture_candidates',p,s,declaration.start(),class_name=p.stem,kind='NAME_BASED_TYPE_CANDIDATE')
            if not any('@'+x in s or '.'+x in s for x in ('Controller','RestController','Service','Repository')): continue
            for m in ROLE.finditer(_masked(s)):
                if re.search(r'(?i)(?:example|sample|demo|snippet)', '/'.join(p.relative_to(root).parts[:-1])): continue
                add('components',p,s,m.start(),role=m.group(1),class_name=m.group(2),kind='ANNOTATED_DECLARATION_CANDIDATE')
            continue
        if (attr or method) not in s and not (method and test and cls in s): continue
        if not token.search(s) and not (method and test and cls in s): continue
        masked=_masked(s)
        if method:
            if test and re.search(r'\b'+re.escape(cls)+r'\b',masked):
                for tm in methods(s, masked):
                    tb=masked[tm['start']:tm['end']]; opening=tb.find('{')+1
                    if not re.search(r'@(?:[\w.]+\.)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b',tb[:opening]) and not tm['name'].startswith('test'): continue
                    for ref in re.finditer(r'\b'+re.escape(cls)+r'\b',tb[opening:]):
                        add('related_test_candidates',p,s,tm['start']+opening+ref.start(),method=tm['name'],kind='TEST_BODY_CLASS_REFERENCE_NOT_COVERAGE')
            if not token.search(masked): continue
            parsed=list(methods(s, masked))
            for m in parsed:
                body=masked[m['start']:m['end']]; off=body.find('{')+1
                for c in re.finditer(r'(?<![\w$])'+re.escape(method)+r'\s*\(',body[off:]):
                    pos=m['start']+off+c.start()
                    prefix=masked[max(m['start']+off,pos-200):pos]
                    receiver=re.search(r'([\w$]+(?:\s*\.\s*[\w$]+)*)\s*\.\s*$',prefix)
                    receiver=receiver.group(1).replace(' ','') if receiver else None
                    explicit_outer=receiver == cls+'.this' and p.name == cls+'.java'
                    kind='EXPLICIT_ENCLOSING_CLASS_RECEIVER' if explicit_outer else 'SYNTACTIC_CALL_NOT_RESOLVED'
                    add('direct_caller_candidates',p,s,pos,method=m['name'],kind=kind,is_test=test,receiver=receiver)
                    if explicit_outer:
                        add('qualified_caller_evidence',p,s,pos,method=m['name'],receiver=receiver,kind=kind)
                    if test and (m['name'].startswith('test') or re.search(r'@(?:[\w.]+\.)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b',body[:off])): add('related_test_candidates',p,s,pos,method=m['name'],kind='TEST_BODY_CALL_NOT_RESOLVED')
        else:
            for x in token.finditer(masked):
                tail=masked[x.end():x.end()+20]; head=masked[max(0,x.start()-4):x.start()]
                kind='WRITE_CANDIDATE' if re.match(r'\s*=(?!=)',tail) else 'READ_WRITE_CANDIDATE' if re.match(r'\s*(?:\+\+|--|[+*/%-]=)',tail) or re.search(r'(?:\+\+|--)\s*$',head) else 'REFERENCE_CANDIDATE'
                add('related_test_candidates' if test else 'attribute_references',p,s,x.start(),attribute=attr,kind=kind)
    response=result(root,query,rows,counts,scanned,skipped,limited,'PARTIAL_SOURCE_EVIDENCE',cls,method,attr)
    response['source_cache_hits']=cache_hits
    response['inventory_cache_hit']=inventory_hit
    response['inventory_max_age_seconds']=60
    response['analysis_elapsed_ms']=round((time.monotonic()-start)*1000)
    return response

def result(root,query,rows,counts,scanned,skipped,limited,status,cls,method,attr):
    lines=[f'{status}: {cls+"."+method if method else attr or "architecture"}', 'Live source candidates; no compiler-resolved call graph, transitive data flow or verified test coverage.']
    for kind, items in rows.items():
        lines.append(f'{kind}: {counts[kind]} observations')
        for x in items[:20]: lines.append(f"- {x['file']}:{x['line']} {x['statement']}")
    if not rows.get('components') and not method and not attr: lines.append('No explicit production stereotype declarations found; name-based type candidates are separate; composed annotations and framework roles are not verified.')
    if limited or skipped: lines.append('Scan incomplete; absence is not proof of nonexistence.')
    return dict(status=status,source='PHASE13_BOUNDED_SOURCE',project_path=str(root),query=query,target_class=cls,target_method=method,attribute=attr,files_read=scanned,files_skipped=skipped,scan_incomplete=limited or bool(skipped),truncated=limited or any(counts[k]>len(rows[k]) for k in counts),counts=dict(counts),**dict(rows),evidence_verified=False,execution_verified=False,impact_verified=False,complete_impact=False,cross_method_dataflow_verified=False,regression_impact_verified=False,answer='\n'.join(lines))
