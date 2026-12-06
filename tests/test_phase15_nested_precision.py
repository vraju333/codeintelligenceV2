from services.agent.history_precision import classify, rank
from services.agent.historical_structure import annotate
import pytest


def test_string_not_assignment():
    assert classify('Log.java','@@','+ "logStartOffset=" + logStartOffset','logStartOffset') == 'SYMBOL_REFERENCE'
    assert classify('Log.java','@@','+ "logStartOffset=" + offset','logStartOffset') == 'STRING_REFERENCE'
    assert classify('Log.java','@@','+ this.logStartOffset = offset;','logStartOffset') == 'ASSIGNMENT_CANDIDATE'
    assert classify('Log.java','@@','+ long logStartOffset = offset;','logStartOffset') == 'LOCAL_DECLARATION_CANDIDATE'


def test_nested_tags():
    symbol='FetchRequest.Builder.build'
    assert classify('FetchRequest.java','@@ [CI_AST_BODY:build] [CI_AST_OWNER:FetchRequest.Builder.build]','+ return value;',symbol)=='AST_METHOD_BODY_CHANGE'
    assert classify('FetchRequest.java','@@ [CI_AST_BODY:build] [CI_AST_OWNER:FetchRequest.SimpleBuilder.build]','+ build();',symbol) is None


def test_java_nested_parser():
    pytest.importorskip('tree_sitter_java')
    source='class FetchRequest {\n class Builder {\n int build() {\n return 1;\n }\n }\n}'
    diff='diff --git a/FetchRequest.java b/FetchRequest.java\n--- a/FetchRequest.java\n+++ b/FetchRequest.java\n@@ -4 +4 @@\n- return 0;\n+ return 1;'
    matches=list(annotate('.', 'abc',diff,lambda *args:source,qualified=True))
    assert all('[CI_AST_OWNER:FetchRequest.Builder.build]' in h for _,h,_ in matches)
