"""Conservative changed-line evidence classification; not semantic resolution."""
import re
from pathlib import PurePosixPath
from collections import Counter


def aliases(name):
    if not name or name[0].isupper():
        return {name}
    cap = name[0].upper() + name[1:]
    return {name, 'get'+cap, 'set'+cap, 'is'+cap}


def scope(path):
    parts = path.replace('\\', '/').lower().split('/')
    stem = PurePosixPath(path).stem
    if any(p in {'benchmark','benchmarks','jmh','microbenchmarks'} for p in parts):
        return 'BENCHMARK'
    if any(p in {'mock','mocks','testfixtures'} for p in parts) or stem.startswith('Mock'):
        return 'MOCK'
    if any(p in {'test','tests','test-common','integration-tests','unit','test-fixtures'} for p in parts) or re.search(r'(?:Test|Tests|TestCase)$',stem) or stem.startswith('test_'):
        return 'TEST'
    return 'PRODUCTION'


def normalized(line):
    # Preserve whitespace inside quoted strings; do not normalize Python indentation.
    return re.sub(r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')|\s+', lambda m: m.group(1) or ' ', line).strip()


def classify(path, hunk, line, symbol):
    body = line[1:].strip()
    if not body or body.startswith(('//','/*','*','#','import ','package ','from ')):
        return None
    name = symbol.rsplit('.',1)[-1]
    parts = symbol.split('.')
    owner = next((p for p in parts[:-1] if p[:1].isupper()), parts[-2] if len(parts)>1 else '')
    if owner and PurePosixPath(path).stem != owner:
        return None
    names = {name} if owner else aliases(name)
    match = re.compile(r'(?<![\w$])(?:'+ '|'.join(map(re.escape,sorted(names)))+r')(?![\w$])')
    code = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', " ", body)
    if hunk == "[CI_RENAME]":
        if not match.search(body) and PurePosixPath(path).stem != name: return None
        kind = "FILE_RENAME_REFERENCE"
    elif re.search(r"\[CI_AST_BODY:"+re.escape(name)+r"\]", hunk) and (len(parts)<=2 or "[CI_AST_OWNER:"+symbol+"]" in hunk):
        kind = "AST_METHOD_BODY_CHANGE"
    elif not match.search(body):
        if name[:1].isupper() and PurePosixPath(path).stem == name and not owner:
            kind = 'CLASS_FILE_CHANGE'
        elif re.search(r'\b'+re.escape(name)+r'\s*\(', hunk.split('@@')[-1]):
            kind = 'METHOD_CONTEXT_CANDIDATE'
        else:
            return None
    elif re.search(r'(?<![\w$])'+re.escape(name)+r'\s*(?:[+*/%-]?=(?!=|>)|\+\+|--)', code):
        kind = 'LOCAL_DECLARATION_CANDIDATE' if re.search(r'\b(?:val|var|long|int|boolean|String|double|float|short|byte)\s+'+re.escape(name)+r'\s*=', code) else 'ASSIGNMENT_CANDIDATE'
    elif match.search(body) and not match.search(code):
        kind = 'STRING_REFERENCE'
    elif re.search(r'\b(?:def|fun)\s+'+re.escape(name)+r'\s*\(',body) or re.search(r'\b(?:public|private|protected|static|final|override)\b[^;=]*\b'+re.escape(name)+r'\s*\(',body):
        kind = 'DECLARATION_CANDIDATE'
    elif any(re.search(r'\b'+re.escape(a)+r'\s*\(',body) for a in names-{name}):
        kind = 'ACCESSOR_REFERENCE'
    else:
        kind = 'SYMBOL_REFERENCE'
    # Nested owner identity cannot be established from a zero-context diff.
    if len(parts)>2:
        identity = re.search(r'\[CI_AST_OWNER:([^\]]+)\]', hunk)
        if identity:
            if identity.group(1) != symbol: return None
        else:
            kind = 'QUALIFIED_OWNER_CANDIDATE'
    return kind if scope(path)=='PRODUCTION' else scope(path)+'_REFERENCE'


def clean_matches(matches, symbol):
    """Remove paired whitespace-only lines within the same file/hunk (not Python)."""
    counts = Counter((p,h,normalized(l[1:]),l[0]) for p,h,l in matches if not p.endswith('.py'))
    remaining = {k:min(v,counts.get((*k[:3], '+' if k[3]=='-' else '-'),0)) for k,v in counts.items()}
    out=[]
    for p,h,l in matches:
        k=(p,h,normalized(l[1:]),l[0])
        if remaining.get(k,0):
            remaining[k]-=1
            continue
        kind=classify(p,h,l,symbol)
        if kind: out.append((p,h,l,kind))
    return list(dict.fromkeys(out))


def rank(kind):
    if kind.startswith(('TEST_','MOCK_','BENCHMARK_')): return 3
    if kind in {'ASSIGNMENT_CANDIDATE','DECLARATION_CANDIDATE','CLASS_FILE_CHANGE'}: return 0
    if kind == 'LOCAL_DECLARATION_CANDIDATE': return 1
    if kind=='AST_METHOD_BODY_CHANGE': return 0
    if kind=='METHOD_CONTEXT_CANDIDATE': return 1
    return 2


def evidence_priority(kind):
    """Fine-grained ordering within the existing primary/secondary scope."""
    return (rank(kind), {
        'AST_METHOD_BODY_CHANGE': 0, 'ASSIGNMENT_CANDIDATE': 1,
        'DECLARATION_CANDIDATE': 2, 'CLASS_FILE_CHANGE': 3,
        'LOCAL_DECLARATION_CANDIDATE': 0, 'METHOD_CONTEXT_CANDIDATE': 1,
        'ACCESSOR_REFERENCE': 0, 'SYMBOL_REFERENCE': 1,
        'QUALIFIED_OWNER_CANDIDATE': 2, 'FILE_RENAME_REFERENCE': 3,
        'STRING_REFERENCE': 4,
    }.get(kind, 5))


def commit_priority(subject, matches):
    """Migration titles are hints, not proof of behavior preservation."""
    best = min((evidence_priority(m[3]) for m in matches))
    migration = bool(re.search(r'\b(?:move|moves|moved|migrate|migration|rename|renaming|refactor|refactoring|cleanups?)\b', subject, re.I))
    return (best[0], int(migration), best[1])


def ordered_matches(matches):
    # Stable ordering preserves original order within each evidence category.
    return sorted(matches, key=lambda m: evidence_priority(m[3]))
