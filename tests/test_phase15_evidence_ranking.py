from services.agent.history_precision import classify, rank, commit_priority, ordered_matches


def row(kind):
    return ('Log.java', '@@', '+ line', kind)


def test_direct_before_local_and_reference():
    body = row('AST_METHOD_BODY_CHANGE')
    local = row('LOCAL_DECLARATION_CANDIDATE')
    assignment = row('ASSIGNMENT_CANDIDATE')
    reference = row('SYMBOL_REFERENCE')
    assert ordered_matches([reference, local, assignment, body]) == [body, assignment, local, reference]
    assert commit_priority('Fix offset', [assignment]) < commit_priority('Add local', [local])


def test_migration_hint_preserves_scope():
    assignment = row('ASSIGNMENT_CANDIDATE')
    assert commit_priority('Fix offset', [assignment]) < commit_priority('Move LogManager to storage', [assignment])
    assert commit_priority('Move LogManager to storage', [assignment])[0] == 0
    assert rank('TEST_REFERENCE') == rank('MOCK_REFERENCE') == rank('BENCHMARK_REFERENCE') == 3


def test_nested_body_beats_declaration():
    assert ordered_matches([row('DECLARATION_CANDIDATE'), row('AST_METHOD_BODY_CHANGE')])[0][3] == 'AST_METHOD_BODY_CHANGE'
    assert classify('FetchRequest.java','@@ [CI_AST_BODY:build] [CI_AST_OWNER:FetchRequest.SimpleBuilder.build]','+ return value;', 'FetchRequest.Builder.build') is None
