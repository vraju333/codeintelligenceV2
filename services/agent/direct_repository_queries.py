"""Explicit repository queries, independent of model and external knowledge sources."""
import re
import subprocess
from collections import defaultdict
from bisect import bisect_right
from time import monotonic
from pathlib import Path, PurePosixPath
from services.agent.code_understanding_service import _masked
from services.agent.repository_source_analysis import methods

IDENT = r'[A-Za-z_$][\w$]*'
REFERENCE = re.compile(r'^(?:which|what|list|show|find)\s+(?:all\s+)?methods\s+(?:that\s+)?(?:reference|references|use|uses|call|calls)\s+`?('+IDENT+r')`?(?:\s+in\s+`?('+IDENT+r')`?)?$', re.I)
IMPACT = re.compile(r'^(?:what\s+is\s+the\s+|show\s+(?:the\s+)?|find\s+(?:the\s+)?)?impact\s+of\s+(?:changing|modifying|updating|the\s+field|the\s+attribute)\s+`?('+IDENT+r')`?(?:\s+in\s+`?('+IDENT+r')`?)?$', re.I)
JIRA_GIT = re.compile(r'^(?:show|list|find|which)\s+(?:all\s+)?(?:git\s+)?commits\s+(?:related to|for|of|mentioning|linked to)\s+([A-Za-z][A-Za-z0-9_]*-\d+)$', re.I)

def run(root, *args, allowed=(0,)):
    p = subprocess.run(['git','-C',str(root),*args], capture_output=True, timeout=20)
    if p.returncode not in allowed:
        raise ValueError('Git command failed')
    return p.stdout.decode('utf-8', errors='replace')

def answer(query, project, *, intent=None):
    q = query.strip().rstrip('?.!')
    ref, impact, ticket = REFERENCE.fullmatch(q), IMPACT.fullmatch(q), JIRA_GIT.fullmatch(q)
    if intent is not None:
        ref = intent.intent in ('SOURCE_REFERENCES','SOURCE_CALLS')
        impact = intent.intent == 'SOURCE_IMPACT'
        ticket = intent.intent == 'JIRA_GIT_HISTORY'
    if not (ref or impact or ticket): return None
    result = dict(query=query, source='DIRECT_REPOSITORY_EVIDENCE', execution_verified=False, impact_verified=False, complete_impact=False)
    def finish(status, text, **extra):
        return dict(result, status=status, answer=text, **extra)
    if not project or not Path(project).is_dir(): return finish('PROJECT_UNAVAILABLE','Select an accessible repository.')
    root = Path(project).resolve()
    try:
        if ticket:
            key = (intent.symbol if intent is not None else ticket[1]).upper()
            pattern = r'(^|[^[:alnum:]_])'+key+r'([^[:alnum:]_-]|$)'
            raw = run(root,'log','--all','--extended-regexp','--regexp-ignore-case','--grep='+pattern,'--format=%H%x09%s','-n','51')
            commits = [dict(sha=s.split('\t',1)[0],subject=s.split('\t',1)[1]) for s in raw.splitlines() if '\t' in s]
            return finish('FOUND' if commits else 'NOT_FOUND', '\n'.join(c['sha']+' — '+c['subject'] for c in commits[:50]) or 'No matching local Git commits.', git_commits=commits[:50], git_commit_evidence={'GIT':{'commits':commits[:50]}}, truncated=len(commits)>50, scope='LOCAL_REFS_COMMIT_MESSAGES', jira_requirement_verified=False)
        match = ref or impact
        symbol, owner = (intent.symbol, intent.owner) if intent is not None else match.groups()
        token = re.compile(r'(?<![\w$])'+re.escape(symbol)+r'(?![\w$])')
        # Git performs the candidate scan in native code; only matching files are parsed.
        candidates = run(root,'grep','-l','-z','-F','-e',symbol,'--','*.java',allowed=(0,1)).split('\0')
        rows=[]; skipped=0; total=0; groups=defaultdict(list); deadline=monotonic()+15; incomplete=False
        for rel in filter(None,candidates):
            if monotonic()>deadline:
                incomplete=True; break
            if owner and PurePosixPath(rel).stem != owner: continue
            path=(root/rel).resolve()
            if not path.is_relative_to(root) or not path.is_file(): skipped+=1; continue
            if path.stat().st_size>2_000_000: skipped+=1; continue
            source=path.read_text(encoding='utf-8',errors='replace'); masked=_masked(source)
            if not token.search(masked): continue
            spans=list(methods(source,masked)); lines=source.splitlines(); newlines=[m.start() for m in re.finditer(r"\n",source)]
            seen=set()
            for occurrence in token.finditer(masked):
                pos=occurrence.start(); containing=[m for m in spans if m['start']<=pos<m['end']]
                method=min(containing,key=lambda m:m['end']-m['start']) if containing else None
                if ref and not method: continue
                if ref and (intent.intent == 'SOURCE_CALLS' if intent is not None else re.search(r'\bcalls?\b',q,re.I)):
                    if not re.match(r'\s*\(',masked[occurrence.end():]): continue
                    if pos < masked.find('{',method['start'],method['end']): continue
                line=bisect_right(newlines,pos)+1
                row=dict(file=rel,line=line,class_name=PurePosixPath(rel).stem,method=method['name'] if method else None,statement=lines[line-1].strip(),evidence_type='LEXICAL_SOURCE_REFERENCE',source_kind='TEST' if '/src/test/' in '/'+rel or rel.endswith('Test.java') else 'BENCHMARK' if 'benchmark' in rel.lower() or '/jmh/' in '/'+rel else 'SOURCE')
                key=(rel,row["method"],line)
                if key in seen: continue
                seen.add(key); total+=1
                groups[(row["source_kind"],rel)].append(row)
        # Allocate evidence fairly across files, production first. Keep counts
        # independent of display limits; never infer dataflow from spelling.
        summaries=[]
        for (kind,rel), matches in sorted(groups.items()):
            summaries.append(dict(file=rel,source_kind=kind,reference_count=len(matches),methods=sorted({r['method'] for r in matches if r['method']})))
        for kind,limit in [('SOURCE',120),('TEST',30),('BENCHMARK',10)]:
            buckets=[v for (k,_),v in sorted(groups.items()) if k==kind]
            selected=0
            for i in range(max(map(len,buckets),default=0)):
                for bucket in buckets:
                    if i<len(bucket):
                        rows.append(bucket[i]); selected+=1
                        if selected>=limit: break
                if selected>=limit: break
        rows.sort(key=lambda r: ({'SOURCE':0,'TEST':1,'BENCHMARK':2}[r['source_kind']],r['file'],r['line']))
        text='\n'.join(f"{r['file']}:{r['line']} — {r['method'] or '(outside method)'}: {r['statement']}" for r in rows)
        counts={kind:sum(len(v) for (k,_),v in groups.items() if k==kind) for kind in ('SOURCE','TEST','BENCHMARK')}
        ambiguous=bool(impact and not owner and sum(k=='SOURCE' for k,_ in groups)>1)
        header=f"Reference candidates: {total} across {len(groups)} files (production {counts['SOURCE']}, tests {counts['TEST']}, benchmarks {counts['BENCHMARK']}). Showing {len(rows)} rows."
        if ambiguous: header+='\nMultiple source files contain this name. Select a class or declaration before asserting impact.'
        if incomplete or skipped: header+='\nSearch incomplete: some files were not examined.'
        note='Lexical references in tracked working-tree Java files; comments and literals excluded. Method ownership is syntactic, not compiler-resolved. Same-name symbols may be unrelated. Downstream impact and call targets are not verified.'
        return finish('PARTIAL_SOURCE_EVIDENCE' if rows else 'SEARCH_INCOMPLETE' if skipped or incomplete else 'NOT_FOUND', header+'\n'+(text or 'No matching references in supported scope.')+'\n'+note, attribute=symbol, affected_methods=rows, source_reference_count=total, files_skipped=skipped, truncated=total>len(rows) or incomplete or bool(skipped), search_incomplete=incomplete or bool(skipped), reference_groups=summaries, reference_counts=counts, scope_ambiguous=ambiguous, scope='TRACKED_WORKING_TREE', evidence_verified=False)
    except (OSError,ValueError,subprocess.SubprocessError):
        return finish('SEARCH_INCOMPLETE','Repository evidence search could not complete.')
