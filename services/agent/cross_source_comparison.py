"""Conservative comparison of explicitly expressed letter-count constraints."""
import re

def classify_rows(rows, attribute):
    norm=lambda s: re.sub(r'[^a-z0-9]', '', str(s or '').lower())
    return [{**r, 'mapping_relationship': 'DIRECT' if norm(r.get('target_attribute')) == norm(attribute) else 'DEPENDENT_CANDIDATE'} for r in rows]

def compare(rows, changes, requirements):
    out=[]
    for change in changes:
        if change.get('kind') != 'PATTERN_CHANGED': continue
        match=re.fullmatch(r'"?\^\[A-Z\]\{(\d+)(?:,(\d+))?\}\$"?', str(change.get('after','')))
        if not match: continue
        code=(int(match[1]),int(match[2] or match[1]))
        for row in rows:
            if row.get('mapping_relationship') != 'DIRECT': continue
            m=re.search(r'\b(\d+)\s*(?:[-–]|to)\s*(\d+)\s+(?:uppercase\s+)?letters\b', str(row.get('mapping_rule','')), re.I)
            if not m: continue
            bounds=(int(m[1]),int(m[2]))
            out.append(dict(status='LENGTH_CONFLICT' if bounds!=code else 'LENGTH_MATCH', mapping_rule=row['mapping_rule'], provenance=row.get('provenance'), historical_code_rule=change['after'], commit=change.get('commit'), file=change.get('file'), scope='LETTER_COUNT_ONLY'))
    return out
