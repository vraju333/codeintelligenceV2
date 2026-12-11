"""Compare each selected commit against its own parent, not the working tree."""
import re

def comparison_requested(query):
    return bool(re.search(r'\b(compare|difference|differences|versus|vs)\b', query, re.I) and re.search(r'\bcommits?\b', query, re.I))

def compare_latest(trace, paths):
    commits = sorted(trace.get('commits') or [], key=lambda c: c.get('committed_at') or '', reverse=True)[:2]
    by_sha = {c.get('commit'): c for c in (paths or {}).get('commits', [])}
    entries = []
    for c in commits:
        p = by_sha.get(c.get('sha'), {})
        entries.append(dict(sha=c.get('sha'), subject=c.get('subject'), parent=c.get('parent'),
            changed_files=c.get('changed_files', []), semantic_changes=p.get('semantic_changes', []),
            verified_source_paths=p.get('verified_source_paths', []), java_files=c.get('java_files', [])))
    return dict(status='FOUND' if len(entries)==2 else 'INSUFFICIENT_COMMITS', commits=entries,
        scope='EACH_COMMIT_AGAINST_OWN_PARENT', execution_verified=False)

def format_comparison(result):
    lines=['Latest two commit comparison (each against its own parent):']
    for label, c in zip(('Latest', 'Previous'), result['commits']):
        lines.append(f"{label}: {c['sha']} — {c['subject']}")
        for s in c['semantic_changes']:
            lines.append(f"  {s.get('kind')}: {s.get('file')}::{s.get('method') or s.get('constant') or ''}")
            if 'before' in s and 'after' in s: lines.append(f"  {s['before']} -> {s['after']}")
        for f in c['java_files']:
            if not f.get('is_test'):
                lines.extend('  '+line for line in f.get('diff_lines', [])[:20] if line.strip() not in ('+', '-'))
    if result['status'] != 'FOUND': lines.append('Fewer than two matching commits available.')
    return '\n'.join(lines)
