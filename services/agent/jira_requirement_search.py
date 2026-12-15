"""Read-only requirement search; independent of bounded synchronization."""
import json
from urllib.parse import urlsplit
from difflib import SequenceMatcher


def normalize(value):
    return ' '.join(''.join(c.casefold() if c.isalnum() else ' ' for c in str(value or '')).split())


def lookup_phrase(phrase):
    # Strip conversational envelope only inside the already selected search route.
    value = str(phrase or '').strip().rstrip('?.!')
    for prefix in ('jira related to ', 'jiras related to ', 'jira linked to ', 'jira associated with ', 'jira for ', 'find jira for ', 'find jiras for '):
        if value.casefold().startswith(prefix):
            return value[len(prefix):].strip()
    return value


def rank(phrase, rows, warnings=None):
    from math import sqrt
    q = normalize(phrase)
    if not q or not rows: return []
    words = set(q.split())
    texts = [str(r.get('summary') or '') + '\n' + str(r.get('description') or '') for r in rows]
    semantic = [0.0] * len(rows)
    lexical = [0.0] * len(rows)
    try:
        from rank_bm25 import BM25Okapi
        lexical = list(BM25Okapi([normalize(t).split() for t in texts]).get_scores(q.split()))
    except Exception as exc:
        if warnings is not None: warnings.append('BM25 unavailable: '+type(exc).__name__)
    try:
        from services.retrieval.shared_embeddings import shared_embeddings
        model = shared_embeddings()
        v = model.embed_query(phrase)
        vectors = model.embed_documents(texts)
        def cosine(w):
            return sum(a*b for a,b in zip(v,w))/max(1e-12,sqrt(sum(a*a for a in v)*sum(b*b for b in w)))
        semantic = [cosine(w) for w in vectors]
    except Exception as exc:
        if warnings is not None: warnings.append('Semantic retrieval unavailable: '+type(exc).__name__)
    scored = []
    for i,row in enumerate(rows):
        title = normalize(row.get('summary'))
        body = normalize(row.get('description'))
        coverage = len(words & set(title.split())) / len(words)
        body_coverage = len(words & set(body.split())) / len(words)
        exact = q == title
        score = .65*coverage + .25*SequenceMatcher(None,q,title).ratio() + .1*body_coverage
        if exact or (coverage >= .6 and score >= .55) or semantic[i] >= .60 or (body_coverage >= .8 and lexical[i] > 0):
            scored.append(dict(row, match_type='EXACT_TITLE' if exact else 'SEMANTIC_CANDIDATE' if semantic[i]>=.60 else 'TEXT_CANDIDATE', relevance=round(max(score,semantic[i]),3)))
    scored.sort(key=lambda r:(r['match_type']=='EXACT_TITLE',r['relevance']),reverse=True)
    return scored


def date_key(row):
    from datetime import datetime, timezone
    try:
        d = datetime.fromisoformat(str(row.get('created') or '').replace('Z','+00:00'))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, TypeError, OverflowError): return float('-inf')


def search(db, query, project, phrase):
    from db_models import JiraKnowledge, KnowledgeSyncSource
    from config import settings
    from services.agent.ask_workspace_gate import canonical
    from services.knowledge.enterprise_knowledge_sync_service import EnterpriseKnowledgeSyncService
    phrase = lookup_phrase(phrase)
    scope = canonical(project) if project else ''
    rows = [dict(jira_id=r.jira_id, summary=r.title, description=r.requirement, evidence_source='INDEXED', created=r.created_at.isoformat() if getattr(r,'created_at',None) else None) for r in db.query(JiraKnowledge).all() if scope and canonical(r.project_path)==scope]
    warnings = []
    matches = []
    checked = False
    if scope and settings.JIRA_LIVE_ENABLED:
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
                # Search individual meaningful terms as well as the phrase; bounded remote candidate pool.
                terms = list(dict.fromkeys(w for w in text.split() if len(w)>2 and w not in {'the','and','for','with','which','what','how','from','into','jira','jiras'}))[:8]
                clauses = [f'text ~ "{w}"' for w in terms]
                if not clauses: continue
                jql = f'project = {key} AND (' + ' AND '.join(clauses) + ') ORDER BY created DESC'
                checked = True
                connector = EnterpriseKnowledgeSyncService()
                offset = 0
                token = None
                seen = set()
                for page in range(5):
                    payload = dict(jql=jql,maxResults=100,fields=['summary','description','created'])
                    if version=='2': payload['startAt']=offset
                    elif token: payload['nextPageToken']=token
                    data = connector._jira_request('/rest/api/2/search' if version=='2' else '/rest/api/3/search/jql',payload,base_url=base,anonymous=anonymous)
                    batch = data['issues']
                    for issue in batch:
                        issue_key = str(issue.get('key') or '')
                        if issue_key.rsplit('-',1)[0]!=key or issue_key in seen: continue
                        seen.add(issue_key)
                        fields = issue.get('fields') or {}
                        rows.append(dict(jira_id=issue_key,summary=fields.get('summary'),description=fields.get('description'),created=fields.get('created'),evidence_source='LIVE_JIRA'))
                    offset += len(batch)
                    if version=='2':
                        if not batch or offset >= data.get('total',offset): break
                    else:
                        next_token=data.get('nextPageToken')
                        if not next_token or next_token==token: break
                        token=next_token
                else: warnings.append(f'Live search source {source.id}: candidate page limit reached')
            except Exception as exc:
                warnings.append(f'Live search source {source.id}: {type(exc).__name__}')
    matches = rank(phrase, list({r['jira_id']:r for r in rows}.values()), warnings)
    matches.sort(key=lambda r:(date_key(r),r['jira_id']),reverse=True)
    for row in matches: row.pop('description',None)
    return dict(query=query, project_path=project, source='PROJECT_SCOPED_JIRA_REQUIREMENT_SEARCH', status='FOUND' if matches else ('SEARCH_INCOMPLETE' if warnings or not checked else 'NO_MATCH'), jira_matches=matches, candidate_jiras=[r['jira_id'] for r in matches], jiras=[dict(r,title=r['summary']) for r in matches], live_search_attempted=checked, evidence_warnings=warnings, execution_verified=False, impact_verified=False, answer='Requirement search: '+phrase+'\n'+'\n'.join(f"- {r['jira_id']}: {r['summary']} ({r['match_type']}, {r['evidence_source']})" for r in matches)+ ('\nNo relevant matches in searched evidence.' if not matches else '')+'\nRead-only search; implementation not verified.')
