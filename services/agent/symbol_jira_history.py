"""Bounded, project-scoped reverse Git traceability (no LLM)."""
import re
import subprocess
from time import monotonic
from pathlib import Path
from datetime import datetime, timezone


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


def git_only_answer(query, project, symbol):
    from services.agent.jira_commit_trace_service import JiraCommitTraceService
    from services.agent.history_index import EXT, parse
    result = dict(source='GIT_SYMBOL_HISTORY', query=query, project_path=project,
                  symbol=symbol, jiras=[], git_commit_evidence={}, verified_change_jiras=[], evidence_warnings=[])
    def finish(status, message):
        result.update(status=status, answer=message)
        return result
    if not project or not Path(project).is_dir():
        return finish('PROJECT_UNAVAILABLE', 'Select an accessible local Git repository.')
    def run(*args, timeout=5):
        return subprocess.check_output(['git','-C',str(project),*args], encoding='utf-8', errors='replace', timeout=timeout)
    exact = re.compile(r'(?<![\w$])'+re.escape(symbol)+r'(?![\w$])')
    # Git uses POSIX extended regex, not Python lookarounds.
    pattern = '(^|[^[:alnum:]_$])'+re.escape(symbol)+'([^[:alnum:]_$]|$)'
    try:
        records = run('log','--all','HEAD','--no-merges','--no-ext-diff','--no-renames','-n','51','--format=%H%x09%ct%x09%s','-G'+pattern,'--',*EXT,timeout=20).splitlines()
    except (OSError, subprocess.SubprocessError) as exc:
        return finish('SEARCH_INCOMPLETE','Git search could not complete: '+str(exc))
    trace = JiraCommitTraceService(project)
    commits = []
    lines = [f'Git changed-line matches for {symbol}, including commits without JIRA IDs.']
    deadline = monotonic()+20
    for record in records[:50]:
        if monotonic() >= deadline:
            result['evidence_warnings'].append('Evidence time budget reached; results are incomplete.')
            break
        sha, stamp, subject = record.split('\t',2)
        try:
            diff = run('show','--format=','--no-ext-diff','--no-renames','--unified=0',sha,'--',*EXT)
            files = {}
            for path,hunk,line in parse(diff):
                if exact.search(line[1:]):
                    files.setdefault(path,[]).append(dict(hunk=hunk,line=line,evidence_type='GIT_CHANGED_LINE_MATCH'))
            commit = dict(sha=sha,subject=subject,committed_at=datetime.fromtimestamp(int(stamp),timezone.utc).isoformat(),changed_files=list(files),symbol_matches=files,**trace.repository_links(sha,subject))
            commits.append(commit)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            result['evidence_warnings'].append('Evidence unavailable for '+sha+': '+str(exc))
    commits.sort(key=lambda c:c['committed_at'],reverse=True)
    if len(records)>50: result['evidence_warnings'].append('Search limited to 50 matching commits; additional matches exist.')
    if commits: result['git_commit_evidence']['GIT'] = dict(commits=commits,status='GIT_CHANGED_LINE_MATCH')
    for c in commits:
        lines.append(c['sha']+' — '+c['subject']+' — '+c['committed_at'])
        if c.get('url'): lines.append(c['url'])
        for path,matches in c['symbol_matches'].items():
            lines.append(path)
            lines.extend(m['line'] for m in matches[:8])
    lines.extend(result['evidence_warnings'])
    lines.append('Scope: reachable non-merge commits, Java/Scala/Python/Kotlin changed lines; not resolved symbol identity or verified behavioural impact.')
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
    import sqlite3
    from services.agent.history_index import location, refs
    from services.agent.compact_history_index import selected_location, compact_location, matching_rows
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
    result['history_index_provider'] = 'compact-v1' if target == compact_location(project) else 'legacy'
    if not target.exists():
        return finish('SEARCH_INCOMPLETE', 'Historical index missing. Click Sync Project to build the selected index.')
    try:
        with sqlite3.connect(target.as_uri()+'?mode=ro', uri=True, timeout=2) as index:
            meta = dict(index.execute('SELECT key,value FROM meta'))
            if (meta.get('format') == 'compact-v1') != (result['history_index_provider'] == 'compact-v1'):
                return finish('SEARCH_INCOMPLETE', 'Historical index format mismatch. Click Sync Project.')
            if meta.get('complete') != '1' or meta.get('refs') != refs(project):
                return finish('SEARCH_INCOMPLETE', 'Historical index incomplete or stale; click Sync Project.')
            # Rank production evidence before applying the commit cap. Existing index is read-only.
            exact = re.compile(r'(?<![\w$])'+re.escape(name)+r'(?![\w$])')
            class_query = bool(re.search(r'\bclass\s+[`"\']?'+re.escape(symbol)+r'\b|'+re.escape(symbol)+r'[`"\']?\s+class\b', query, re.I))
            qualified_ref = re.compile(r'(?<![\w$])'+r'\s*\.\s*'.join(map(re.escape, parts[-2:]))+r'(?![\w$])') if qualified else None
            def classify(path, line, hunk):
                body = line[1:].strip()
                if not body or body.startswith(('import ', 'from ', '//', '/*', '*', '#', 'package ')):
                    return None
                test = bool(re.search(r'(?i)(?:^|/)(?:test|tests|test-common|testFixtures|integration-tests|unit)(?:/|$)', path)) or bool(re.search(r'(?:Test|Tests|TestCase)$', Path(path).stem))
                if qualified:
                    if qualified_ref.search(body):
                        return 'TEST_REFERENCE' if test else 'QUALIFIED_SYMBOL_REFERENCE'
                    if Path(path).stem != owner or test:
                        return None
                    if exact.search(body) or exact.search(hunk):
                        return 'OWNER_SYMBOL_CONTEXT'
                    # Zero-context diffs may omit the nested declaration entirely.
                    return 'OWNER_FILE_CANDIDATE'
                if test:
                    return 'TEST_REFERENCE' if exact.search(body) else None
                if class_query and Path(path).stem == name:
                    return 'CLASS_FILE_CHANGE'
                if exact.search(body):
                    return 'PRODUCTION_SYMBOL_REFERENCE'
                return None
            candidates = {}
            for sha, subject, path, hunk, line in matching_rows(index, owner if qualified else name):
                if not issue_keys(subject): continue
                kind = classify(path, line, hunk)
                if not kind: continue
                rank = {'CLASS_FILE_CHANGE': 0, 'PRODUCTION_SYMBOL_REFERENCE': 1, 'TEST_REFERENCE': 3, 'QUALIFIED_SYMBOL_REFERENCE': 0, 'OWNER_SYMBOL_CONTEXT': 1, 'OWNER_FILE_CANDIDATE': 2}[kind]
                entry = candidates.setdefault(sha, [subject, rank, []])
                entry[1] = min(entry[1], rank)
                if len(entry[2]) < 500: entry[2].append((path,hunk,line,kind))
            # Test-only commits are not primary engineering impact results.
            # Git timestamps, not SQLite insertion order, determine recency.
            dates = {}
            for record in git(project, 'log', '--all', 'HEAD', '--no-merges', '--format=%H%x09%ct').splitlines():
                sha, sep, stamp = record.partition('\t')
                if sep and stamp.isdigit(): dates[sha] = int(stamp)
            primary = sorted(((sha,v) for sha,v in candidates.items() if v[1]<3), key=lambda item:(-dates.get(item[0],0), item[1][1], item[0]))
            result['test_only_commit_count'] = sum(v[1]==3 for v in candidates.values())
            result['primary_candidate_commit_count'] = len(primary)
            offset = (page-1)*page_size
            selected = primary[offset:offset+page_size]
            result['pagination'] = dict(page=page, page_size=page_size, total_commits=len(primary), total_pages=(len(primary)+page_size-1)//page_size, has_next=offset+page_size<len(primary))
            records = [(sha,v[0]) for sha,v in selected]
            matches_by_sha = {sha:v[2] for sha,v in selected}
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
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
        for path,hunk,line,kind in matches[:500]:
            if (path,hunk,line) in seen: continue
            seen.add((path,hunk,line))
            files.setdefault(path,[]).append({'hunk':hunk,'line':line,'evidence_type':kind})
        if not files:
            continue
        commit = {'committed_at':datetime.fromtimestamp(dates[sha], timezone.utc).isoformat() if sha in dates else None, 'sha':sha,'subject':subject,'changed_files':list(files),'symbol_matches':files, **trace.repository_links(sha,subject)}
        for key in keys:
            group = result['git_commit_evidence'].setdefault(key,{'commits':[],'status':'SYMBOL_CHANGED_LINE_MATCH'})
            group['commits'].append(commit)
            row = rows.get(key)
            if not any(j['jira_id'] == key for j in result['jiras']):
                result['jiras'].append({'jira_id':key,'title':row.title if row else subject,'metadata_available':bool(row), 'evidence_type':'OWNER_FILE_CANDIDATE' if qualified and all(m['evidence_type']=='OWNER_FILE_CANDIDATE' for ms in files.values() for m in ms) else 'PRODUCTION_CHANGED_LINE_MATCH'})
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
    lines.append('Indexed non-merge commits with issue keys in their subjects only. Method identity, callers and regression execution not verified. Qualified searches use owning-file and explicit reference evidence; nested symbol identity is not verified.')
    if not result['jiras'] and result['primary_candidate_commit_count']: return finish('PAGE_EMPTY', 'No results on this page. Request page 1.')
    if not result['jiras']: lines.append('No primary production JIRA matches within indexed coverage; test-only references may exist.')
    return finish('FOUND' if result['jiras'] else ('SEARCH_INCOMPLETE' if result['evidence_warnings'] else 'NOT_FOUND'), '\n'.join(lines))
