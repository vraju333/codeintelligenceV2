"""Read-only requirement search; independent of bounded synchronization."""
import json
from urllib.parse import urlsplit
from difflib import SequenceMatcher


def normalize(value):
    return ' '.join(''.join(c.casefold() if c.isalnum() else ' ' for c in str(value or '')).split())


def rank(phrase, rows):
    q = normalize(phrase)
    words = set(q.split())
    scored = []
    for row in rows:
        title = normalize(row['summary'])
        body = normalize(row.get('description'))
        coverage = len(words & set(title.split())) / max(1, len(words))
        body_coverage = len(words & set(body.split())) / max(1, len(words))
        exact = q == title
        score = 0.65 * coverage + 0.25 * SequenceMatcher(None, q, title).ratio() + 0.1 * body_coverage
        if exact or (coverage >= .6 and score >= .55):
            scored.append((exact, score, row))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [dict(row, match_type='EXACT_TITLE' if exact else 'TEXT_CANDIDATE', relevance=round(score, 3)) for exact, score, row in scored[:10]]


def search(db, query, project, phrase):
    from db_models import JiraKnowledge, KnowledgeSyncSource
    from config import settings
    from services.agent.ask_workspace_gate import canonical
    from services.knowledge.enterprise_knowledge_sync_service import EnterpriseKnowledgeSyncService
    scope = canonical(project) if project else ''
    rows = [dict(jira_id=r.jira_id, summary=r.title, description=r.requirement, evidence_source='INDEXED') for r in db.query(JiraKnowledge).all() if scope and canonical(r.project_path)==scope]
    matches = rank(phrase, rows)
    warnings = []
    checked = False
    if scope and not any(r['match_type']=='EXACT_TITLE' for r in matches) and settings.JIRA_LIVE_ENABLED:
        for source in db.query(KnowledgeSyncSource).filter_by(source_type='JIRA').all():
            if canonical(source.project_path)!=scope or str(source.enabled).lower()!='true': continue
            try:
                cfg = json.loads(source.config_json or '{}')
                key = str(cfg.get('project_key') or '').upper()
                if not key or not key[0].isalpha() or not all(c.isascii() and (c.isalnum() or c=='_') for c in key): continue
                base = str(source.location or settings.JIRA_BASE_URL).rstrip('/')
                url = urlsplit(base)
                if url.scheme not in ('http','https') or not url.hostname or url.username or url.password or url.query or url.fragment: continue
                anonymous = cfg.get('anonymous', url.hostname=='issues.apache.org')
                if type(anonymous) is not bool or (not anonymous and base != settings.JIRA_BASE_URL.rstrip('/')): continue
                version = str(cfg.get('api_version') or (2 if url.hostname=='issues.apache.org' else 3))
                if version not in ('2','3'): continue
                # JQL literal escaping, not question classification.
                text = normalize(phrase)
                if not text: continue
                jql = f'project = {key} AND summary ~ "\\\"{text}\\\""'
                payload = dict(jql=jql, maxResults=20, fields=['summary','description'])
                checked = True
                data = EnterpriseKnowledgeSyncService()._jira_request('/rest/api/2/search' if version=='2' else '/rest/api/3/search/jql', payload, base_url=base, anonymous=anonymous)
                for issue in data['issues']:
                    issue_key = str(issue.get('key') or '')
                    if issue_key.rsplit('-',1)[0]!=key: continue
                    fields = issue.get('fields') or {}
                    rows.append(dict(jira_id=issue_key, summary=fields.get('summary'), description=fields.get('description'), evidence_source='LIVE_JIRA'))
            except Exception as exc:
                warnings.append(f'Live search source {source.id}: {type(exc).__name__}')
        matches = rank(phrase, list({r['jira_id']:r for r in rows}.values()))
    if any(r['match_type'] == 'EXACT_TITLE' for r in matches):
        matches = [r for r in matches if r['match_type'] == 'EXACT_TITLE']
    for row in matches: row.pop('description',None)
    return dict(query=query, project_path=project, source='PROJECT_SCOPED_JIRA_REQUIREMENT_SEARCH', status='FOUND' if matches else ('SEARCH_INCOMPLETE' if warnings or not checked else 'NO_MATCH'), jira_matches=matches, candidate_jiras=[r['jira_id'] for r in matches], jiras=[dict(r,title=r['summary']) for r in matches], live_search_attempted=checked, evidence_warnings=warnings, execution_verified=False, impact_verified=False, answer='Requirement search: '+phrase+'\n'+'\n'.join(f"- {r['jira_id']}: {r['summary']} ({r['match_type']}, {r['evidence_source']})" for r in matches)+ ('\nNo relevant matches in searched evidence.' if not matches else '')+'\nRead-only search; implementation not verified.')
