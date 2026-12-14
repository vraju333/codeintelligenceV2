"""Project-scoped links from registered Jira connectors; no network calls."""
import json
import re
from urllib.parse import urlsplit
from services.agent.ask_workspace_gate import canonical

TICKET = re.compile(r"\b[A-Z][A-Z0-9_]*-\d+\b")

def resolve_links(result, sources, project, default_base=''):
    if not project:
        return {}
    keys = set(TICKET.findall(json.dumps(result, default=str)))
    candidates = {}
    for row in sources:
        if canonical(row.project_path) != canonical(project) or row.source_type != 'JIRA' or str(row.enabled).lower() != 'true':
            continue
        try:
            config = json.loads(row.config_json or '{}')
            prefix = str(config.get('project_key') or '').upper()
            base = str(row.location or default_base).strip().rstrip('/')
            url = urlsplit(base)
            if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment or any(c.isspace() for c in base):
                continue
            for key in keys:
                if key.rsplit('-', 1)[0] == prefix:
                    candidates.setdefault(key, set()).add(base + '/browse/' + key)
        except (ValueError, TypeError, AttributeError):
            continue
    return {key: next(iter(urls)) for key, urls in candidates.items() if len(urls) == 1}

def attach_links(result, db, project):
    from db_models import KnowledgeSyncSource
    from config import settings
    if project and isinstance(result, dict):
        rows = db.query(KnowledgeSyncSource).filter_by(source_type='JIRA').all()
        result['jira_links'] = resolve_links(result, rows, project, settings.JIRA_BASE_URL)
    return result
