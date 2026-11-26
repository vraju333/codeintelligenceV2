"""Bounded, project-scoped source evidence for attribute impact in large Java repositories.

This is lexical source evidence, not type-resolved data flow or a regression claim.
It deliberately does not invoke an LLM, Git/JIRA, or build a repository-wide call graph.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

SKIP = {'.git', '.gradle', '.idea', 'build', 'target', 'out', '.venv', 'node_modules'}
MAX_MATCHES = 160
MAX_BYTES = 2_000_000


def _java_files(root):
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        for name in sorted(files):
            if name.endswith('.java'):
                yield Path(base) / name


def _is_large(root, threshold=1500):
    for i, _ in enumerate(_java_files(root), 1):
        if i > threshold:
            return True
    return False


def _attribute_from_query(query):
    # Narrow, explicit attribute-impact intent; do not hijack JIRA, mapping,
    # baseline or generic method-impact questions.
    if not re.search(r'\b(?:attribute|field|property|variable|impact)\b', query, re.I):
        return None
    # Explicit method targets take precedence over implicit attribute wording.
    if re.search(r"\b[A-Za-z_$][\w$]*\s*\(", query) or re.search(r"\bmethod\b", query, re.I) and not re.search(r"\bimpact\s+of\s+(?:the\s+)?(?:attribute|field|property)\b", query, re.I) and re.search(r"\b(?:changing|change|signature)\b", query, re.I):
        return None
    patterns = [
        r'\bimpact\s+of\s+(?:the\s+)?(?:attribute\s+|field\s+)?[`\']?([A-Za-z_$][\w$]*)',
        r'\b(?:attribute|field|property)\s+[`\']?([A-Za-z_$][\w$]*)[`\']?\s+(?:impact|usage|usages|references)',
    ]
    for pattern in patterns:
        match = re.search(pattern, query, re.I)
        if match and match.group(1).lower() not in {'the', 'a', 'an', 'this', 'that', 'method', 'change', 'changing', 'modifying', 'updating', 'removing', 'adding', 'renaming', 'a', 'any'}:
            return match.group(1)
    return None


def answer(query: str, project_path: str | None, *, threshold: int = 1500):
    attr = _attribute_from_query(query or '')
    if not attr or not project_path:
        return None
    root = Path(project_path).expanduser().resolve()
    if not root.is_dir() or not _is_large(root, threshold):
        return None

    token = re.compile(r'(?<![\w$])' + re.escape(attr) + r'(?![\w$])', re.I)
    accessor = re.compile(r'\b(?:get|set|is)' + re.escape(attr[0].upper() + attr[1:]) + r'\s*\(', re.I)
    method_decl = re.compile(r'\b([A-Za-z_$][\w$]*)\s*\([^;{}]*\)\s*(?:throws\s+[\w.,\s]+)?\{')
    matches = []
    tests = []
    scanned = 0
    skipped = 0
    total_matches = 0
    for path in _java_files(root):
        try:
            if path.stat().st_size > MAX_BYTES:
                skipped += 1
                continue
            code = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            skipped += 1
            continue
        scanned += 1
        if not token.search(code) and not accessor.search(code):
            continue
        rel = path.relative_to(root).as_posix()
        is_test = '/src/test/' in '/' + rel or path.name.endswith('Test.java') or path.name.endswith('Tests.java')
        lines = code.splitlines()
        last_method = None
        for lineno, line in enumerate(lines, 1):
            decl = method_decl.search(line)
            if decl and decl.group(1) not in {'if', 'for', 'while', 'switch', 'catch', 'synchronized'}:
                last_method = decl.group(1)
            if not (token.search(line) or accessor.search(line)):
                continue
            total_matches += 1
            evidence = {'file': rel, 'line': lineno, 'class_name': path.stem,
                        'method_candidate': last_method, 'statement': line.strip()[:240],
                        'kind': 'ACCESSOR_CALL' if accessor.search(line) else 'FIELD_TOKEN',
                        'evidence_type': 'SOURCE_LEXICAL_REFERENCE'}
            dest = tests if is_test else matches
            if len(dest) < MAX_MATCHES:
                dest.append(evidence)
    lines = [f'Large-repository source attribute impact: {attr}',
             f'Project: {root}', f'Java files scanned: {scanned}; unreadable/oversized: {skipped}',
             f'Source reference lines: {total_matches}; shown: {len(matches) + len(tests)}',
             'Source references (lexical, not confirmed read/write or data flow):']
    for item in matches[:40]:
        lines.append(f"- {item['file']}:{item['line']} {item['statement']}")
    lines.append('Related test source references (not proof of test coverage):')
    for item in tests[:20]:
        lines.append(f"- {item['file']}:{item['line']} {item['statement']}")
    lines.append('Downstream data flow, callers, mappings and regression impact: NOT VERIFIED by lexical search.')
    if total_matches > len(matches) + len(tests):
        lines.append('Source references truncated; full repository was still scanned.')
    return {'status': 'PARTIAL_SOURCE_EVIDENCE' if total_matches else 'NOT_FOUND',
            'source': 'LARGE_REPOSITORY_ATTRIBUTE_SOURCE', 'attribute': attr,
            'project_path': str(root), 'affected_methods': matches,
            'related_test_candidates': tests, 'source_reference_count': total_matches,
            'files_scanned': scanned, 'files_skipped': skipped,
            'evidence_verified': False, 'cross_method_dataflow_verified': False,
            'regression_impact_verified': False, 'complete_impact': False, 'impact_verified': False, 'truncated': total_matches > len(matches) + len(tests),
            'answer': '\n'.join(lines)}
