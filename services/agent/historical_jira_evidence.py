"""Local Git evidence independent of indexed requirement availability."""
import re
from pathlib import Path
from services.agent.ask_workspace_gate import JIRA_KEY


def keys_in(query):
    return list(dict.fromkeys(k.upper() for k in JIRA_KEY.findall(query or '')))


def test_evidence(item):
    methods = item.get('changed_methods', [])
    return dict(item, changed_methods=[m for m in methods if m.get('is_test_method')],
                other_changed_methods=[m for m in methods if not m.get('is_test_method')])


def collect(query, project, keys, *, compare=False, tests_only=False, trace_factory=None):
    result = dict(query=query, project_path=project, source='LOCAL_JIRA_HISTORY',
                  execution_verified=False, impact_verified=False, complete_impact=False,
                  git_commit_evidence={}, git_commits=[], evidence_warnings=[])
    if not project or not Path(project).is_dir():
        return dict(result, status='PROJECT_UNAVAILABLE', answer='Select an accessible repository.')
    if trace_factory is None:
        from services.agent.jira_commit_trace_service import JiraCommitTraceService
        trace_factory = JiraCommitTraceService
    if not keys or len(keys)>5 or any(not JIRA_KEY.fullmatch(k) for k in keys):
        return dict(result, status='CLARIFICATION_REQUIRED', answer='Specify one to five valid issue keys.')
    service = trace_factory(project)
    lines=[]; files={}; tests={}; missing=[]
    for key in keys:
        try:
            trace=service.analyse(key)
        except Exception as exc:
            trace={'jira':key,'status':'GIT_UNAVAILABLE','commits':[]}
            result['evidence_warnings'].append(f'{key}: {type(exc).__name__}')
        commits=trace.get('commits',[])
        if not commits: missing.append(key)
        files[key]=sorted({f for c in commits for f in c.get('changed_files',[])})
        tests[key]=[dict(commit_sha=c['sha'], **test_evidence(f)) for c in commits for f in c.get('java_files',[]) if f.get('is_test')]
        if tests_only:
            files[key]=sorted({f['file'] for f in tests[key]})
            commits=[dict(c, java_files=[test_evidence(f) for f in c.get('java_files',[]) if f.get('is_test')],
                          changed_files=[f['file'] for f in c.get('java_files',[]) if f.get('is_test')]) for c in commits if any(f.get('is_test') for f in c.get('java_files',[]))]
        result['git_commit_evidence'][key]=dict(trace, commits=commits)
        result['git_commits'].extend(commits)
        lines.append(f'{key}: {len(commits)} local Git commits ({trace.get("status")}).')
        if tests_only and not tests[key]: lines.append('No Java or Scala test-file changes identified in retrieved commits.')
        for c in commits:
            lines.append(f"{c['sha']} — {c.get('subject','')}")
            for f in c.get('java_files',[]):
                lines.append(f"  {f['file']}")
                if tests_only:
                    lines.extend(f"    {m['change']} test: {m['method']}" for m in f.get('changed_methods', []))
                    if f.get('method_resolution') == 'FILE_ONLY':
                        lines.append('    Scala test file changed; individual test methods unresolved.')
                lines.extend('    '+d for d in f.get('diff_lines',[])[:12])
    result['historical_test_changes']=tests
    result['tests_only']=tests_only
    result['missing_git_jira_ids']=missing
    if compare:
        common=sorted(set.intersection(*(set(v) for v in files.values()))) if files and not missing else []
        result['jira_comparison']={'files_by_jira':files,'common_files':common,'scope':'EACH_COMMIT_AGAINST_OWN_PARENT','complete':False,'comparison_scope':'JAVA_AND_SCALA_TEST_FILES' if tests_only else 'ALL_CHANGED_FILES'}
        lines.append('Common changed files: '+(', '.join(common) or 'None established'))
    lines.append('Historical changes only; requirement intent, downstream impact and test execution are not established by Git evidence.')
    result['status']='PARTIAL_MATCH' if result['git_commits'] and missing else 'FOUND' if result['git_commits'] else 'NO_TEST_CHANGES' if tests_only and not missing and not result['evidence_warnings'] else 'GIT_UNAVAILABLE' if result['evidence_warnings'] else 'NOT_FOUND'
    result['answer']='\n'.join(lines)
    return result


def attach_requirements(result, db, project, keys):
    """Attach only locally indexed requirements from the selected workspace."""
    from db_models import JiraKnowledge
    from services.agent.ask_workspace_gate import canonical
    scope = canonical(project)
    if not scope or not keys:
        return result
    rows = db.query(JiraKnowledge).filter(JiraKnowledge.jira_id.in_(keys)).all()
    requirements = {r.jira_id.upper(): {"jira_id": r.jira_id, "title": r.title,
                    "requirement": r.requirement} for r in rows
                    if canonical(r.project_path) == scope}
    result["jira_requirements"] = requirements
    result["missing_requirement_jira_ids"] = [k for k in keys if k not in requirements]
    result["jira_requirement_verified"] = len(requirements) == len(keys)
    result["answer"] += "\nIndexed requirements (selected workspace only):"
    for key in keys:
        row = requirements.get(key)
        result["answer"] += "\n" + key + ": " + ((row["title"] or "") + " — " + (row["requirement"] or "")) if row else "\n" + key + ": not locally indexed; live Jira not checked."
    return result
