from services.agent.cross_source_comparison import classify_rows, compare

def test_versioned_conflicts():
    rows=classify_rows([dict(target_attribute='countryCode',mapping_rule='Trim + uppercase; 2-3 letters',provenance={'document_version':v}) for v in ('V1','V2')]+[dict(target_attribute='accountType',mapping_rule='countryCode+accountType')], 'countryCode')
    result=compare(rows,[dict(kind='PATTERN_CHANGED',after='"^[A-Z]{2}$"',commit='abc')],[])
    assert len(result)==2
    assert all(r['status']=='LENGTH_CONFLICT' for r in result)
    assert rows[-1]['mapping_relationship']=='DEPENDENT_CANDIDATE'

def test_unknown_regex_not_compared():
    assert compare([], [dict(kind='PATTERN_CHANGED',after='.*')], []) == []
