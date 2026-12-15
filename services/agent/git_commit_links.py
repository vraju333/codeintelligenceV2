"""Enrich returned Git evidence only; never change retrieval membership or ranking."""
from services.agent.git_evidence_enrichment import _git, commit_url, SHA


def attach_commit_links(result, project):
    if not isinstance(result, dict) or not project:
        return result
    rows = list(result.get('git_commits') or [])
    for container in (result, result.get('engineering_evidence') or {}):
        for group in (container.get('git_commit_evidence') or {}).values():
            if isinstance(group, dict):
                rows.extend(group.get('commits') or [])
    comparison = result.get('commit_comparison') or {}
    if isinstance(comparison, dict):
        rows.extend(comparison.get('commits') or [])
    def key(row):
        return str(row.get('sha') or row.get('commit') or row.get('hash') or row.get('commit_sha') or '').lower()
    rows = [row for row in rows if isinstance(row, dict) and SHA.fullmatch(key(row))]
    shas = sorted({key(row) for row in rows})
    if not shas:
        return result
    remote = _git(project, 'remote', 'get-url', 'origin')
    links = {}
    metadata = {}
    for start in range(0, len(shas), 100):
        raw = _git(project, 'show', '-s', '--no-patch', '--format=%H%x00%an%x00%aI%x00%cn%x00%cI', *shas[start:start+100])
        for line in (raw or '').splitlines():
            parts = line.split('\x00')
            if len(parts) == 5 and SHA.fullmatch(parts[0]):
                metadata[parts[0].lower()] = dict(zip(('author','author_date','committer','committed_at'), parts[1:]))
    for row in rows:
        sha = key(row)
        row.setdefault('sha', sha)
        for field, value in metadata.get(sha, {}).items():
            if not row.get(field): row[field] = value
        try:
            url = commit_url(remote, sha)
        except ValueError:
            url = None
        if url:
            links[sha] = url
            if not row.get('url'): row['url'] = url
    result['git_commit_links'] = links
    return result
