"""Attach links to existing commit evidence, without per-commit Git calls."""
from services.agent.git_evidence_enrichment import _git, commit_url, SHA


def attach_commit_links(result, project):
    if not isinstance(result, dict) or not project:
        return result
    rows = list(result.get('git_commits') or [])
    for group in (result.get('git_commit_evidence') or {}).values():
        if isinstance(group, dict):
            rows.extend(group.get('commits') or [])
    comparison = result.get('commit_comparison') or {}
    if isinstance(comparison, dict):
        rows.extend(comparison.get('commits') or [])
    shas = {str(row.get('sha') or '').lower() for row in rows if isinstance(row, dict)}
    shas = {sha for sha in shas if SHA.fullmatch(sha)}
    if not shas:
        return result
    remote = _git(project, 'remote', 'get-url', 'origin')
    links = {}
    for sha in sorted(shas):
        try:
            url = commit_url(remote, sha)
        except ValueError:
            continue
        if url:
            links[sha] = url
    result['git_commit_links'] = links
    return result
