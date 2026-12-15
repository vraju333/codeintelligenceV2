"""Filter scoped file history, never consult the unfiltered Jira inventory."""
import re
from datetime import datetime, timezone


def explicit_java_files(query):
    # Entity extraction only; not natural-language intent classification.
    return list(dict.fromkeys(re.findall(r'(?<![\w.])[\w$./\\-]+\.java\b', query, re.I)))


def _date(row):
    try:
        value = datetime.fromisoformat(str(row.get('committed_at')).replace('Z', '+00:00'))
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return datetime.min.replace(tzinfo=timezone.utc)


def filter_file_history(result):
    if result.get('status') not in ('FOUND', 'PARTIAL_MATCH', 'NOT_FOUND'):
        return result
    from services.agent.ask_workspace_gate import JIRA_KEY
    rows = sorted(result.get('git_commits', []), key=_date, reverse=True)
    groups = {}
    selected = []
    for row in rows:
        keys = list(dict.fromkeys(k.upper() for k in JIRA_KEY.findall(row.get('subject') or '')))
        if keys:
            selected.append(row)
        for key in keys:
            groups.setdefault(key, {'jira': key, 'commits': []})['commits'].append(row)
    result.update(source='JAVA_FILE_EVIDENCE', jira_filtered=True, git_commits=selected,
                  git_commit_evidence=groups, jiras=[{'jira_id': key} for key in groups],
                  status=('PARTIAL_MATCH' if result.get('status') == 'PARTIAL_MATCH' else 'FOUND' if groups else 'NOT_FOUND'))
    lines = [f'{key}: {len(group["commits"])} matching commits' for key, group in groups.items()]
    for key, group in groups.items():
        lines.extend(f'{key} — {c["sha"]} — {c.get("subject", "")} — {c.get("author", "")} — {c.get("committed_at", "")}' for c in group['commits'])
    lines.append('Jira IDs are derived from commit subjects on the current file-history page; other pages may contain additional issues. Requirement ownership and method-level impact are not established.')
    result['answer'] = '\n'.join(lines)
    return result
