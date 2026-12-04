from services.agent.history_precision import aliases, clean_matches, classify, rank
from services.agent.requirement_history_search import terms, matches_request


def test_accessors():
    assert 'getCountryCode' in aliases('countryCode')
    assert classify('src/Mapper.java','@@','+ target.setCountryCode(source.getCountryCode());','countryCode')=='ACCESSOR_REFERENCE'


def test_noise():
    assert classify('src/Log.java','@@','+ // logStartOffset','logStartOffset') is None
    assert classify('src/Log.java','@@','+ logEndOffset = 1;','logStartOffset') is None
    assert rank(classify('storage/src/test/LogManagerTest.java','@@','+ logStartOffset = 1;','logStartOffset'))==3
    assert rank(classify('jmh/src/Log.java','@@','+ logStartOffset = 1;','logStartOffset'))==3


def test_formatting():
    assert not clean_matches([('A.java','@@','- foo(x);'),('A.java','@@','+   foo(x);')],'foo')
    assert clean_matches([('a.py','@@','- foo(x)'),('a.py','@@','+   foo(x)')],'foo')


def test_qualified():
    assert classify('Other.java','@@','+ build();','FetchRequest.Builder.build') is None
    assert classify('FetchRequest.java','@@','+ fetchData = x;','FetchRequest.Builder.build') is None
    assert classify('FetchRequest.java','@@','+ build();','FetchRequest.Builder.build')=='QUALIFIED_OWNER_CANDIDATE'


def test_requirement():
    assert matches_request('Find requirements about restricting customer country values to two alphabetic characters.')
    assert {'country','2','letter'} <= terms('countryCode exactly two letters')
    assert not matches_request('Explain CAS-2 requirements and code changes')
