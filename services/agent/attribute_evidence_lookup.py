"""Explicit attribute evidence lookup, independent of source-analysis routes."""
import re

REQUEST = re.compile(r'^(?:please\s+)?(?:(?:give me|show me|show|list|find|get|what are|which)\s+)?(?:all\s+|the\s+)*(?P<sources>.+?)\s+(?:related to|associated with|linked to|for|about)\s+(?:the\s+)?(?P<field>[A-Za-z_]\w*(?:[ -][A-Za-z_]\w*){0,3})[?.!]*$', re.I)
SOURCE = re.compile(r'\b(?:jiras?(?:\s+(?:issues?|tickets?|requirements?))?|tickets?|mappings?(?:\s+(?:documents?|rows?|files?))?|(?:qa\s+)?tests?(?:\s*(?:cases?|suites?|documents?|scenarios?))?)\b', re.I)

def parse(query):
    m = REQUEST.fullmatch(' '.join(query.split()))
    if not m: return None
    raw = m['sources']; field = m['field']
    if re.search(r'\b(?:and|or|impact|change|latest|history|please|code|git)\b', field, re.I): return None
    matches = list(SOURCE.finditer(raw))
    rest = SOURCE.sub('', raw)
    if not matches or re.sub(r'\b(?:and|or|all|the)\b|[\s,&+]+', '', rest, flags=re.I): return None
    kinds = list(dict.fromkeys('JIRA' if x.group().lower().startswith(('jira','ticket')) else 'MAPPINGS' if x.group().lower().startswith('mapping') else 'TESTS' for x in matches))
    return kinds, field

def answer(db, query, project_path):
    plan = parse(query)
    if not plan: return None
    from config import settings
    from services.agent.ask_mapping_documents_service import mapping_documents_answer, extract_attribute
    from services.agent.jira_search_routing import answer as jira_answer
    from services.knowledge.test_suite_service import TestSuiteService
    kinds, raw = plan
    field = extract_attribute(raw) or raw
    if not re.fullmatch(r"[A-Za-z_]\w*", field):
        field = raw
    project = str(project_path or getattr(settings,'JAVA_PROJECT_PATH',None) or getattr(settings,'PYTHON_PROJECT_PATH',None) or '').strip()
    result = dict(query=query, attribute=field, project_path=project, source='ATTRIBUTE_EVIDENCE_LOOKUP', requested_sources=kinds, execution_verified=False, impact_verified=False, evidence_warnings=[], source_status={})
    result['presentation_plan'] = dict(schema_version='1.0', planner='EXPLICIT_SOURCE_LOOKUP', primary_sections=kinds, secondary_sections=[], complete_impact=False, evidence_preserved=True, impact_verified=False)
    if not project: return dict(result,status='PROJECT_REQUIRED',answer='Select a project before searching evidence.')
    lines=[]
    for kind in kinds:
        try:
            if kind=='JIRA':
                data=jira_answer(db,'give me jiras related to '+field,project) or {}
                rows=data.get('jira_matches',[])
                result['jira_matches']=rows
                result['jiras']=[dict(r,title=r.get('summary')) for r in rows]
                result['candidate_jiras']=data.get('candidate_jiras',[])
                lines.append(data.get('answer','JIRA lookup unavailable.'))
                count=len(rows)
            elif kind=='MAPPINGS':
                data=mapping_documents_answer(db,'mapping documents for '+field,project_path=project)
                for key in ('mapping_rows','mapping_documents','mapping_count','workbook_discovery'): 
                    if key in data: result[key]=data[key]
                lines.append(data.get('answer','Mapping lookup unavailable.'))
                count=len(data.get('mapping_rows',[]))
            else:
                data=TestSuiteService().search(db,project_path=project,attribute=field,limit=500)
                result['test_suites']=data
                count=data['count']
                from services.agent.sdlc_report_service import unique_cases
                groups = {}
                for record in data.get('test_cases', []):
                    groups.setdefault(str(record.get('jira') or '').upper(), []).append(record)
                unique = [case for records in groups.values() for case in unique_cases(records)]
                data['unique_test_cases'] = unique
                data['unique_count'] = len(unique)
                data['unique_count_complete'] = count == len(data.get('test_cases', []))
                qualifier = '' if data['unique_count_complete'] else ' (returned records only)'
                lines.append(f'Imported test records for {field}: {count}; unique test cases: {len(unique)}{qualifier} (not executed).')
                lines.extend(f"- {r.get('test_id','')}: {r.get('scenario','')} — " + '; '.join(str(src.get('filename') or '') for src in r['sources']) for r in unique[:30])
            result['source_status'][kind]='FOUND' if count else 'NOT_FOUND'
        except Exception as exc:
            result['source_status'][kind]='ERROR'
            result['evidence_warnings'].append(f'{kind}: {type(exc).__name__}')
            lines.append(f'{kind} retrieval failed; no absence claim made.')
    states=list(result['source_status'].values())
    result['status']='FOUND' if all(s=='FOUND' for s in states) else 'PARTIAL_MATCH' if 'FOUND' in states else 'ERROR' if 'ERROR' in states else 'NOT_FOUND'
    result['answer']='\n\n'.join(lines)
    return result
