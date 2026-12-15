import ast
import json
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace, ModuleType
from unittest.mock import patch, Mock
from time import perf_counter
from services.agent.ask_intent_router import Intent, _classify_once
from services.agent.historical_jira_evidence import attach_requirements

class TicketRoutes(unittest.TestCase):
    def test_dispatch_before_gate(self):
        # Execute the actual router function without starting database/model services.
        tree = ast.parse(Path('routers/knowledge_agent_router.py').read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_ask_with_presentation')
        ns = dict(perf_counter=perf_counter, log=logging.getLogger('test'))
        exec(compile(ast.Module(body=[fn], type_ignores=[]), '<router>', 'exec'), ns)
        modules = {}
        def stub(name, **attrs):
            m=ModuleType(name); m.__dict__.update(attrs); modules[name]=m
        gate=Mock(side_effect=AssertionError('historical request blocked'))
        stub('services.agent.ask_presentation_planner', plan_presentation=Mock())
        stub('services.agent.ask_workspace_gate', is_connector_inventory=Mock(), connector_inventory=Mock(), foreign_jira_guard=gate)
        stub('services.agent.symbol_jira_history', answer=Mock(), git_only_answer=Mock())
        direct=Mock(return_value=None)
        stub('services.agent.direct_repository_queries', answer=direct)
        from services.agent import historical_jira_evidence as history
        collect=Mock(return_value={'status':'FOUND','answer':'history'})
        stub('services.agent.historical_jira_evidence', keys_in=history.keys_in, collect=collect, attach_requirements=lambda r,*_:r)
        for q, intent in [('Show impact of ABC-1',None),('Show complete implementation details of ABC-1 including files and tests',Intent('OTHER')),('Show impact of ABC-1',Intent('SOURCE_IMPACT','ABC')),('Compare tests ABC-1 and ABC-2',Intent('JIRA_TEST_COMPARISON')),('Compare code ABC-1 and ABC-2',Intent('JIRA_CODE_COMPARISON'))]:
            with self.subTest(q=q), patch.dict('sys.modules',modules), patch('services.agent.ask_intent_router.classify',return_value=intent):
                r=ns['_ask_with_presentation'](SimpleNamespace(query=q,project_path='repo'),Mock())
                self.assertEqual(r['status'],'FOUND')
                self.assertEqual(collect.call_args.kwargs['tests_only'],bool(intent and intent.intent=='JIRA_TEST_COMPARISON'))
        gate.assert_not_called()
    def test_scope(self):
        r=_classify_once('How has amount in Ledger changed historically?',lambda _:json.dumps({'intent':'GIT_HISTORY','symbol':'amount','owner':'Ledger'}))
        self.assertEqual(r.owner,'Ledger')
    def test_ticket_not_attribute(self):
        with self.assertRaises(ValueError):
            _classify_once('Show impact of ABC-1',lambda _:json.dumps({'intent':'SOURCE_IMPACT','symbol':'ABC'}))
    def test_requirements_isolation(self):
        model=Mock(); model.jira_id.in_.return_value=None
        db=Mock(); db.query.return_value.filter.return_value.all.return_value=[SimpleNamespace(jira_id='ABC-1',project_path='other',title='secret',requirement='secret'),SimpleNamespace(jira_id='ABC-2',project_path='repo',title='local',requirement='local')]
        with patch.dict('sys.modules',{'db_models':SimpleNamespace(JiraKnowledge=model)}):
            r=attach_requirements({'answer':'history'},db,'repo',['ABC-1','ABC-2'])
        self.assertNotIn('secret',r['answer']); self.assertEqual(r['missing_requirement_jira_ids'],['ABC-1'])
