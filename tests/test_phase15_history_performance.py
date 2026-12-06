import subprocess
from services.agent.history_batch import HistoricalSources
from services.agent.historical_structure import spans
from services.agent.history_index import git


def test_batch_blob_cache(tmp_path):
    def run(*args):
        subprocess.check_call(['git', '-C', str(tmp_path), *args])
    run('init'); run('config', 'user.email', 'test@example.com'); run('config', 'user.name', 'Test')
    (tmp_path / 'a.py').write_text('def calculate():\n    return 1\n')
    run('add', '.'); run('commit', '-m', 'first')
    run('commit', '--allow-empty', '-m', 'second')
    with HistoricalSources(tmp_path) as reader:
        expected = spans(git(tmp_path, 'show', 'HEAD:a.py'), '.py')
        assert reader.load('HEAD', 'a.py') == expected
        assert reader.load('HEAD^', 'a.py') == expected
        assert reader.hits == 1


def test_historical_invalid_escape_warning():
    import warnings
    source = 'def historical():\n    return "' + chr(92) + '."\n'
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        assert spans(source, '.py') == [('historical', 1, 2, 2)]
    assert not caught
    assert spans('def broken(:', '.py') == []
