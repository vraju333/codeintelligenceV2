from services.agent.historical_structure import annotate, spans
from services.agent.history_precision import clean_matches, rank


def test_python_body_without_identifier():
    old='def calculate():\n    x = 1\n    return x\n'
    new=old.replace('return x','return x + 1')
    diff='diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -3 +3 @@\n-    return x\n+    return x + 1'
    def git(project, *args): return old if '^:' in args[-1] else new
    matches=list(annotate('.', 'abc', diff, git))
    assert len(matches)==2
    assert all(m[3]=='AST_METHOD_BODY_CHANGE' for m in clean_matches(matches,'calculate'))
    assert not clean_matches(matches,'unrelated')


def test_rename_is_reference():
    diff='diff --git a/Old.py b/New.py\nsimilarity index 100%\nrename from Old.py\nrename to New.py'
    matches=list(annotate('.', 'abc', diff, None))
    assert clean_matches(matches,'New')[0][3]=='FILE_RENAME_REFERENCE'
    assert rank('FILE_RENAME_REFERENCE')==2
