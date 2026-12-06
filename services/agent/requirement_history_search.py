"""Project-scoped requirement-first lexical discovery, independent of Git history."""
import re
from collections import Counter

STOP=set('find show list all historical related requirements requirement jira jiras about to of the a an in for including not implemented customer values value restricting'.split())

def terms(text):
    text=re.sub(r'([a-z0-9])([A-Z])',r'\1 \2',text or '').lower()
    words=re.findall(r'[a-z0-9]+',text)
    synonyms={'two':'2','three':'3','alphabetic':'letter','alphabetical':'letter','letters':'letter','characters':'letter','character':'letter','countries':'country','validation':'validate','validating':'validate','validated':'validate'}
    return {synonyms.get(w,w) for w in words if w not in STOP}

def matches_request(query):
    return bool(len(terms(query)) >= 2 and re.search(r'\b(?:requirements?|jiras?)\b',query,re.I) and re.search(r'\b(?:find|list|show|historical)\b',query,re.I) and not re.search(r'\b[A-Z][A-Z0-9_]*-\d+\b|\b(?:git|commits?|impact|mapping|code changes|latest|methods?|tests?|traceability|compare|attribute|class)\b',query,re.I) and (re.search(r'\brequirements?\b',query,re.I) or re.search(r'\bnot implemented\b',query,re.I)))

def search(db,query,project):
    from db_models import JiraKnowledge
    from services.lineage.mapping_intelligence_service import MappingIntelligenceService
    canonical=MappingIntelligenceService._canonical_project_key
    base=dict(source='INDEXED_JIRA_REQUIREMENT_SEARCH',query=query,project_path=project,jiras=[],verified_change_jiras=[])
    if not project: return dict(base,status='PROJECT_REQUIRED',answer='Select a project.')
    q=terms(query)
    ranked=[]
    for row in db.query(JiraKnowledge).all():
        if canonical(row.project_path or '')!=canonical(project): continue
        title=terms(row.title); body=terms(row.requirement)
        overlap=q & (title|body)
        if not overlap or len(overlap)<min(2,len(q)): continue
        if {"country", "code"} <= q and "country" not in overlap: continue
        score=2*len(q&title)+len(overlap)
        ranked.append((score,row.jira_id,row,overlap))
    ranked.sort(key=lambda x:(-x[0],x[1]))
    for score,key,row,overlap in ranked[:50]:
        base['jiras'].append(dict(jira_id=key,title=row.title,requirement=row.requirement,metadata_available=True,matched_terms=sorted(overlap),evidence_type='REQUIREMENT_TEXT_MATCH'))
    base.update(status='FOUND' if ranked else 'NOT_FOUND',total_candidates=len(ranked),answer='Indexed requirement text matches (lexical candidates, not implementation verification):\n'+'\n'.join(f"{r['jira_id']} — {r['title']}" for r in base['jiras']))
    return base
