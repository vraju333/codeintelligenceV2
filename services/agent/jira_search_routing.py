"""Explicit attribute-to-JIRA lookup; no generic retrieval fallback."""
import re

_PATTERN = re.compile(r'^(?:(?:please\s+)?(?:give\s+me|show\s+me|show|list|find|get|which|what\s+are)\s+)?(?:all\s+|the\s+)*(?:jiras?|tickets?|issues?)\s+(?:related\s+to|linked\s+to|associated\s+with|mentioning|for|about)\s+(?:the\s+)?([\w]+(?:[ -][\w]+){0,3})(?:\s+please)?[?.!]*$', re.I)

def target(query):
    m = _PATTERN.fullmatch(query.strip())
    if not m: return None
    value = re.sub(r'\s+please$', '', m.group(1), flags=re.I)
    if re.search(r'\b(?:and|or|git|commits?|mapping|tests?|code|impact|latest|history|scenario)\b', value, re.I): return None
    return value

def scope(value):
    return str(value or '').strip().replace('\\','/').rstrip('/').casefold()

def search_rows(rows, project, attribute):
    # Match complete field spellings, including camelCase and separators.
    parts = re.findall(r'[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+', attribute)
    pattern = re.compile(r'(?<![A-Za-z0-9])' + r'[_ .-]*'.join(map(re.escape, parts or [attribute])) + r'(?![A-Za-z0-9])', re.I)
    return [dict(jira_id=r.jira_id, summary=r.title, project_path=r.project_path, evidence_excerpt=(m.group(0) if (m := pattern.search((r.title or '')+'\n'+(r.requirement or ''))) else '')) for r in rows if scope(project) and scope(r.project_path)==scope(project) and pattern.search((r.title or '')+'\n'+(r.requirement or ''))]

def answer(db, query, project_path):
    attribute = target(query)
    if attribute is None: return None
    from config import settings
    from db_models import JiraKnowledge
    project = project_path or getattr(settings,'JAVA_PROJECT_PATH',None)
    matches = search_rows(db.query(JiraKnowledge).order_by(JiraKnowledge.jira_id).all(), project, attribute) if scope(project) else []
    status = 'FOUND' if matches else ('NO_INDEXED_MATCH' if scope(project) else 'PROJECT_NOT_SELECTED')
    lines = [f'Indexed JIRA requirements mentioning {attribute}: {len(matches)}.']
    lines += [f"- {r['jira_id']}: {r['summary'] or '(untitled)'}" for r in matches]
    if not matches: lines.append('No matching indexed JIRA evidence in the selected project. No mapping documents substituted.')
    lines.append('Requirement mentions only; live Jira status and implementation links are not verified.')
    return dict(query=query, project_path=project, attribute=attribute, source='PROJECT_SCOPED_JIRA_ATTRIBUTE', status=status, answer='\n'.join(lines), candidate_jiras=[r['jira_id'] for r in matches], jira_matches=matches, verified_jira_links=[], execution_verified=False)
