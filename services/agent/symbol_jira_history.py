"""Bounded, project-scoped reverse Git traceability (no LLM)."""
import re
import subprocess
from time import monotonic
from pathlib import Path
from datetime import datetime, timezone
from services.agent.history_precision import aliases, clean_matches, rank, commit_priority, ordered_matches, evidence_priority


def nested_matches(project, sha, matches, symbol, deadline, sources=None):
    """Resolve nested syntax ownership on demand against historical source.

    V3 postings remain unchanged. Fail closed on timeout rather than claiming
    an unverified nested match.
    """
    if len(symbol.split('.')) <= 2:
        return clean_matches(list(dict.fromkeys(matches)), symbol)
    from services.agent.historical_structure import annotate
    owner = next((p for p in symbol.split('.')[:-1] if p[:1].isupper()), '')
    paths = sorted({p for p, _, _ in matches if Path(p).stem == owner})
    if not paths:
        return []
    def bounded_git(project, *args):
        remaining = deadline - monotonic()
        if remaining < 0.1:
            raise subprocess.TimeoutExpired(args, 0)
        return subprocess.run(['git','-C',str(project),*args], capture_output=True,
                              check=True, timeout=min(5,remaining)).stdout.decode('utf-8','replace')
    diff = bounded_git(project,'show','--format=','--no-ext-diff','--no-renames','--unified=0',sha,'--',*paths)
    verified = [(p,h,l) for p,h,l in annotate(project,sha,diff,bounded_git,source_spans=(lambda rev,path: sources.load(rev,path,qualified=True,deadline=deadline)) if sources else None,qualified=True)
                if '[CI_AST_OWNER:'+symbol+']' in h]
    return clean_matches(verified,symbol)


def checked_candidates(project, raw, symbol, warnings):
    """Retain completed candidates when historical verification is interrupted."""
    from services.agent.history_batch import HistoricalSources
    deadline = monotonic() + 20
    with HistoricalSources(project) as sources:
        for sha, entry in raw.items():
            try:
                cleaned = nested_matches(project, sha, entry[-1], symbol, deadline, sources)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                warnings.append(f'Historical verification incomplete at {sha}: {exc}. Counts cover checked candidates only.')
                if isinstance(exc, subprocess.TimeoutExpired) or monotonic() >= deadline:
                    break
                continue
            yield sha, entry, cleaned


def requested_symbol(query):
    if not re.search(r'\b(?:jiras?|tickets?|issues?)\b', query, re.I):
        return None
    for pattern in (r'\b(?:method|class|attribute|field)\s+(?:named\s+)?[`"\']?([\w$]+(?:\.[\w$]+)*)', r'[`"\']?([\w$]+(?:\.[\w$]+)*)[`"\']?\s+(?:method|class|attribute|field)\b'):
        m = re.search(pattern, query, re.I)
        if m and m.group(1).lower() not in {'in','of','and','or','for','related','the','a','an'}:
            return m.group(1)
    return None


def git_only_symbol(query):
    # Explicit Git-only intent; leave existing JIRA and impact routes untouched.
    m = re.fullmatch(r'\s*(?:find\s+|show\s+|list\s+|get\s+)?(?:all\s+)?(?:historical\s+)?git\s+commits?\s+(?:related\s+to|associated\s+with|for|involving|changing)\s+(?:(?:the\s+)?(?:attribute|field|method|class)\s+)?[`\"\']?([A-Za-z_$][\w$]*)[`\"\']?(?:\s+(?:attribute|field|method|class))?\s*[.!?]?\s*', query, re.I)
    return m.group(1) if m else None


def git_only_answer(query, project, symbol, *, owner=None):
    from services.agent.jira_commit_trace_service import JiraCommitTraceService
    from services.agent.history_index import location, refs
    from services.agent.compact_history_index import current, git_matching_rows, PROVIDER
    from database import engine
    from sqlalchemy.exc import SQLAlchemyError
    result = dict(source='GIT_SYMBOL_HISTORY', query=query, project_path=project,
                  symbol=symbol, jiras=[], git_commit_evidence={}, verified_change_jiras=[], evidence_warnings=[], history_index_provider=PROVIDER)
    if owner:
        result['owner'] = owner
        result['scope'] = 'JAVA_FILE_STEM'
    def finish(status, message):
        result.update(status=status, answer=message)
        return result
    if not project or not Path(project).is_dir():
        return finish('PROJECT_UNAVAILABLE', 'Select an accessible local Git repository.')
    body_only = bool(re.search(r'\b(?:method[- ]body|body of|inside)\b', query, re.I))
    trace = JiraCommitTraceService(project)
    lines = [f'Git changed-line matches for {symbol}, including commits without JIRA IDs.']
    if owner:
        lines.append(f'Scope: changed lines in files named {owner}.java; not compiler-resolved member ownership.')
    key = location(project)
    by_sha = {}
    try:
        with engine.connect().execution_options(isolation_level='REPEATABLE READ') as index:
            index.exec_driver_sql("SET LOCAL statement_timeout = '10s'")
            if not current(index, key, refs(project)):
                return finish('SEARCH_INCOMPLETE', 'Full historical index missing or stale; click Sync Project.')
            name = symbol.rsplit('.',1)[-1]
            parts = symbol.split('.')
            tokens = {next((p for p in parts[:-1] if p[:1].isupper()), parts[-2])} if len(parts)>1 else aliases(name)
            raw = {}
            for token in sorted(tokens):
                for sha, subject, stamp, path, hunk, line in git_matching_rows(index, token, key):
                    if owner and Path(path).name != owner + '.java':
                        continue
                    entry = raw.setdefault(sha, [subject, stamp, []])
                    entry[2].append((path,hunk,line))
            candidates = []
            for sha,(subject,stamp,matches),cleaned in checked_candidates(project,raw,symbol,result["evidence_warnings"]):
                if body_only: cleaned = [m for m in cleaned if m[3]=='AST_METHOD_BODY_CHANGE']
                if not cleaned: continue
                priority = min(rank(m[3]) for m in cleaned)
                candidates.append((priority, -(stamp or 0), sha, subject, stamp, cleaned))
            candidates.sort(key=lambda c:(commit_priority(c[3], c[5]), c[1], c[2]))
            result['secondary_commit_count'] = sum(c[0]>=2 for c in candidates)
            result['test_only_commit_count'] = sum(c[0]==3 for c in candidates)
            primary = [c for c in candidates if c[0]<3]
            page_match = re.search(r'\bpage\s+(\d+)\s*[.!?]?$',query,re.I)
            page = max(1,int(page_match.group(1))) if page_match else 1
            offset=(page-1)*50
            result['pagination']=dict(page=page,page_size=50,total_commits=len(primary),total_pages=(len(primary)+49)//50,has_next=offset+50<len(primary))
            for priority,_,sha,subject,stamp,matches in primary[offset:offset+50]:
                c = dict(sha=sha,subject=subject,committed_at=datetime.fromtimestamp(stamp,timezone.utc).isoformat() if stamp is not None else None,changed_files=[],symbol_matches={}, evidence_rank=priority)
                for path,hunk,line,kind in ordered_matches(matches)[:500]:
                    if path not in c['symbol_matches']: c['changed_files'].append(path)
                    c['symbol_matches'].setdefault(path,[]).append(dict(hunk=hunk,line=line,evidence_type=kind))
                by_sha[sha]=c
            if result['pagination']['has_next']:
                result['evidence_warnings'].append(f'More candidates: request page {page+1}.')
    except (OSError, ValueError, SQLAlchemyError, subprocess.SubprocessError) as exc:
        return finish('SEARCH_INCOMPLETE', 'Historical index unavailable: '+str(exc))
    commits = list(by_sha.values())
    for c in commits:
        c.update(trace.repository_links(c['sha'],c['subject']))
    if commits: result['git_commit_evidence']['GIT'] = dict(commits=commits,status='GIT_CHANGED_LINE_MATCH')
    for c in commits:
        lines.append(c['sha']+' — '+c['subject']+' — '+str(c['committed_at']))
        if c.get('url'): lines.append(c['url'])
        for path,matches in c['symbol_matches'].items():
            lines.append(path)
            lines.extend(m['line'] for m in matches[:8])
    lines.extend(result['evidence_warnings'])
    lines.append('Scope: reachable non-merge commits; production candidates ranked before references; migration/refactoring titles are lower-priority hints within each evidence tier. Test/mock/benchmark-only commits excluded: '+str(result.get('test_only_commit_count',0))+'. Not resolved symbol identity or verified behavioural impact.')
    if body_only:
        lines.append('Syntax ownership is limited to parsed Java, Scala and Python methods; same-line bodies and parse failures are not fully covered; nested Java/Scala ownership is checked on demand.')
        if not commits: return finish('SEARCH_INCOMPLETE', '\n'.join(lines))
    if not commits: lines.append('No matching commits returned within this search scope.')
    return finish('SEARCH_INCOMPLETE' if result['evidence_warnings'] else ('FOUND' if commits else 'NOT_FOUND'),'\n'.join(lines))


def answer(db, query, project):
    git_symbol = git_only_symbol(query)
    if git_symbol:
        return git_only_answer(query, project, git_symbol)
    symbol = requested_symbol(query)
    if not symbol:
        return None
    from db_models import JiraKnowledge
    from services.lineage.mapping_intelligence_service import MappingIntelligenceService
    from services.agent.jira_commit_trace_service import JiraCommitTraceService
    result = dict(source='SYMBOL_JIRA_HISTORY', query=query, project_path=project, symbol=symbol,
                  jiras=[], git_commit_evidence={}, verified_change_jiras=[], evidence_warnings=[])
    def finish(status, message):
        result.update(status=status, answer=message)
        return result
    if not project or not Path(project).is_dir():
        return finish('PROJECT_UNAVAILABLE', 'Select an accessible local Git repository.')
    from sqlalchemy.exc import SQLAlchemyError
    from database import engine
    from services.agent.history_index import location, refs
    from services.agent.compact_history_index import selected_location, matching_rows, current, PROVIDER
    name = symbol.rsplit('.',1)[-1]
    parts = symbol.split('.')
    qualified = len(parts) > 1
    # Java convention: first capitalized segment is the owning source file.
    owner = next((part for part in parts[:-1] if part[:1].isupper()), parts[-2] if qualified else name)
    page_match = re.search(r'\bpage\s+(\d+)\s*[.!?]?$', query, re.I)
    page = max(1, int(page_match.group(1))) if page_match else 1
    page_size = 50
    from services.agent.history_index import git
    canonical = MappingIntelligenceService._canonical_project_key
    rows = {r.jira_id.upper():r for r in db.query(JiraKnowledge).all() if canonical(r.project_path)==canonical(project)}
    prefixes = {key.rsplit('-',1)[0] for key in rows}
    def issue_keys(subject):
        return list(dict.fromkeys(k for k in re.findall(r'\b[A-Z][A-Z0-9_]*-\d+\b', subject) if k.split('-')[0] != 'KIP' and (not prefixes or k.rsplit('-',1)[0] in prefixes)))
    target = selected_location(project)
    result['history_index_provider'] = PROVIDER
    try:
        with engine.connect().execution_options(isolation_level='REPEATABLE READ') as index:
            if not current(index, target, refs(project)):
                return finish('SEARCH_INCOMPLETE', 'Historical index missing or stale; click Sync Project.')
            raw = {}
            tokens = {owner} if qualified else aliases(name)
            for token in sorted(tokens):
                for sha, subject, path, hunk, line in matching_rows(index, token, target):
                    if issue_keys(subject):
                        raw.setdefault(sha,[subject,[]])[1].append((path,hunk,line))
            candidates = {}
            for sha,(subject,matches),cleaned in checked_candidates(project,raw,symbol,result["evidence_warnings"]):
                if cleaned:
                    candidates[sha]=[subject,min(rank(m[3]) for m in cleaned),ordered_matches(cleaned)]
            # Test-only commits are not primary engineering impact results.
            # Git timestamps, not database insertion order, determine recency.
            dates = {}
            for record in git(project, 'log', '--all', 'HEAD', '--no-merges', '--format=%H%x09%ct').splitlines():
                sha, sep, stamp = record.partition('\t')
                if sep and stamp.isdigit(): dates[sha] = int(stamp)
            primary = sorted(((sha,v) for sha,v in candidates.items() if v[1]<3), key=lambda item:(commit_priority(item[1][0], item[1][2]), -dates.get(item[0],0), item[0]))
            result['test_only_commit_count'] = sum(v[1]==3 for v in candidates.values())
            result['primary_candidate_commit_count'] = len(primary)
            offset = (page-1)*page_size
            selected = primary[offset:offset+page_size]
            result['pagination'] = dict(page=page, page_size=page_size, total_commits=len(primary), total_pages=(len(primary)+page_size-1)//page_size, has_next=offset+page_size<len(primary))
            records = [(sha,v[0]) for sha,v in selected]
            matches_by_sha = {sha:v[2] for sha,v in selected}
    except (OSError, ValueError, SQLAlchemyError, subprocess.SubprocessError) as exc:
        return finish('SEARCH_INCOMPLETE', 'Historical index unavailable: '+str(exc))
    if result['pagination']['has_next']:
        result['evidence_warnings'].append(f'More matching commits exist. Repeat the question ending with page {page+1}.')
    trace = JiraCommitTraceService(project)
    lines = [f'Historical changed-line evidence for {symbol}. Identifier or owning filename match; not proof of resolved symbol identity or behavioural impact.']
    prefixes = {key.rsplit('-',1)[0] for key in rows}
    exact = re.compile(r'(?<![\w$])'+re.escape(name)+r'(?![\w$])')
    for sha, subject in records[:50]:
        keys = issue_keys(subject)
        if not keys: continue
        files = {}
        seen = set()
        matches = matches_by_sha[sha]
        if len(matches)>500: result['evidence_warnings'].append('Evidence lines limited for '+sha)
        for path,hunk,line,kind in ordered_matches(matches)[:500]:
            if (path,hunk,line) in seen: continue
            seen.add((path,hunk,line))
            files.setdefault(path,[]).append({'hunk':hunk,'line':line,'evidence_type':kind})
        if not files:
            continue
        commit = {'committed_at':datetime.fromtimestamp(dates[sha], timezone.utc).isoformat() if sha in dates else None, 'sha':sha,'subject':subject,'changed_files':list(files),'symbol_matches':files, 'evidence_rank':min(rank(m[3]) for m in matches), **trace.repository_links(sha,subject)}
        for key in keys:
            group = result['git_commit_evidence'].setdefault(key,{'commits':[],'status':'SYMBOL_CHANGED_LINE_MATCH'})
            group['commits'].append(commit)
            row = rows.get(key)
            if not any(j['jira_id'] == key for j in result['jiras']):
                result['jiras'].append({'jira_id':key,'title':row.title if row else subject,'metadata_available':bool(row), 'evidence_type':min((m['evidence_type'] for ms in files.values() for m in ms),key=evidence_priority)})
            lines.append(f'{key} — {subject} — {sha}')
            if commit.get('url'): lines.append(commit['url'])
            for path,matches in files.items():
                lines.append(path)
                for match in matches[:8]: lines.append(match['hunk']+' '+match['line'])
    # Compare complete patches only for same-issue, same-subject candidates on this page.
    # Preserve every SHA and pagination count; equivalence is a presentation annotation.
    patch_cache = {}
    budget = monotonic() + 8
    for group in result['git_commit_evidence'].values():
        by_subject = {}
        for commit in group['commits']:
            by_subject.setdefault(commit['subject'], []).append(commit)
        for siblings in by_subject.values():
            if len(siblings) < 2: continue
            for commit in siblings:
                sha = commit['sha']
                if sha not in patch_cache and monotonic() < budget:
                    try:
                        patch = subprocess.run(['git','-C',str(project),'show','--format=','--no-ext-diff','--no-renames','--binary',sha],capture_output=True,check=True,timeout=2).stdout
                        out = subprocess.run(['git','patch-id','--stable'],input=patch,capture_output=True,check=True,timeout=2).stdout.split()
                        patch_cache[sha] = out[0].decode('ascii') if out else None
                    except (OSError, subprocess.SubprocessError, UnicodeError):
                        patch_cache[sha] = None
                if patch_cache.get(sha): commit['patch_id'] = patch_cache[sha]
    lines.append(f"Page {page} of {result['pagination']['total_pages']}; {len(records)} of {result['primary_candidate_commit_count']} matching commits.")
    lines.append(f"Test-only candidate commits excluded from primary results: {result['test_only_commit_count']}.")
    lines.extend(result['evidence_warnings'])
    lines.append('Indexed non-merge commits with issue keys in their subjects only. Method identity, callers and regression execution not verified. Qualified searches require symbol evidence in the owning file; nested Java/Scala syntax ownership is checked on demand; overload and semantic identity are not verified.')
    if not result['jiras'] and result['primary_candidate_commit_count'] and not result['evidence_warnings']: return finish('PAGE_EMPTY', 'No results on this page. Request page 1.')
    if not result['jiras']: lines.append('No primary production JIRA matches within indexed coverage; test-only references may exist.')
    return finish('SEARCH_INCOMPLETE' if any(w.startswith('Historical verification incomplete') for w in result['evidence_warnings']) else ('FOUND' if result['jiras'] else ('SEARCH_INCOMPLETE' if result['evidence_warnings'] else 'NOT_FOUND')), '\n'.join(lines))
