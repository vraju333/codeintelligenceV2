"""Opt-in live integration test. Uses existing JIRA data; no outage required."""
import os
import unittest
from unittest.mock import patch
from sqlalchemy.exc import DBAPIError

@unittest.skipUnless(os.getenv('CI_RUN_JIRA_PGVECTOR_TEST') == '1', 'Live test is opt-in')
class JiraPgvectorIntegration(unittest.TestCase):
    def test_scoped_pgvector(self):
        from database import SessionLocal
        from services.jira.jira_knowledge_service import jira_knowledge_service as service
        from services.retrieval.vector_store import PgVectorStore, StaleIndexError
        cases = [(r'D:\AIlearning\customer-account-service', 'customer country code validation', 'CAS-2', 'CAS-'),
                 (r'D:\AIlearning\kafka', 'flush file on Windows', 'KAFKA-21075', 'KAFKA-')]
        with SessionLocal() as db:
            for project, query, expected, prefix in cases:
                with self.subTest(project=project):
                    baseline = service.search(db, query, 5, project)
                    self.assertEqual(len(baseline), 5)
                    self.assertEqual(baseline[0]['jira_id'], expected)
                    self.assertTrue(all(r['vector_provider'] == 'pgvector' for r in baseline))
                    failure = DBAPIError('simulated vector search', {}, OSError('injected disconnect'), connection_invalidated=True)
                    with patch.object(PgVectorStore, 'search', side_effect=failure) as injected:
                        with self.assertRaises(DBAPIError):
                            service.search(db, query, 5, project)
                        injected.assert_called_once()
                    for row in baseline:
                        self.assertTrue(row['jira_id'].startswith(prefix))
                        self.assertEqual(service._normalize_scope(row['project_path']), service._normalize_scope(project))
                    with patch.object(PgVectorStore, 'search', return_value=[]):
                        self.assertEqual(service.search(db, query, 5, project), [])
                    with patch.object(PgVectorStore, 'search', side_effect=DBAPIError('simulated SQL error', {}, ValueError('bad SQL'))):
                        with self.assertRaises(DBAPIError):
                            service.search(db, query, 5, project)
                    with patch.object(PgVectorStore, 'search', side_effect=StaleIndexError('injected stale revision')):
                        with patch.object(service, '_sync', side_effect=StaleIndexError('injected stale revision')):
                            with self.assertRaises(StaleIndexError):
                                service.search(db, query, 5, project)
                    recovered = service.search(db, query, 5, project)
                    self.assertTrue(all(r['vector_provider'] == 'pgvector' for r in recovered))
                    self.assertEqual([r['jira_id'] for r in baseline], [r['jira_id'] for r in recovered])
                    print(f'{prefix} primary, connection error, empty, SQL error, stale rejection, recovery: PASS')
