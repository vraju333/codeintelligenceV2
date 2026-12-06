import subprocess
from services.agent import symbol_jira_history as history

def test_partial_results(monkeypatch):
    def verify(project, sha, matches, symbol, deadline, sources):
        if sha == 'second':
            raise subprocess.TimeoutExpired('git', .01)
        return matches
    monkeypatch.setattr(history, 'nested_matches', verify)
    warnings = []
    raw = {'first': ['subject', ['evidence']], 'second': ['subject', []], 'third': ['subject', []]}
    result = list(history.checked_candidates('.', raw, 'A.B.build', warnings))
    assert result == [('first', raw['first'], ['evidence'])]
    assert 'incomplete' in warnings[0]
