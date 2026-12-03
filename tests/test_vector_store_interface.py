import unittest
from unittest.mock import MagicMock
from sqlalchemy.exc import DBAPIError
from services.retrieval.vector_store import PgVectorStore, StaleIndexError, vector_literal, validate_scope

class Tests(unittest.TestCase):
    def setUp(self):
        self.engine = MagicMock()
        self.conn = self.engine.begin.return_value.__enter__.return_value
        self.store = PgVectorStore(self.engine, 'jira', 'project-a')
        self.embedding = [0.0] * 384

    def test_empty(self):
        self.conn.execute.return_value.scalar_one_or_none.return_value = 'r'
        self.conn.execute.return_value.all.return_value = []
        self.assertEqual(self.store.search(self.embedding, 1, 'r'), [])
        for call in self.conn.execute.call_args_list:
            self.assertEqual(call.args[1]['project'], 'project-a')
            self.assertEqual(call.args[1]['collection'], 'jira')

    def test_connection_error(self):
        self.conn.execute.side_effect = DBAPIError('select', {}, OSError(), connection_invalidated=True)
        with self.assertRaises(DBAPIError):
            self.store.search(self.embedding, 1, 'r')

    def test_stale(self):
        self.conn.execute.return_value.scalar_one_or_none.return_value = 'old'
        with self.assertRaises(StaleIndexError):
            self.store.search(self.embedding, 1, 'r')
        self.conn.execute.assert_called_once()

    def test_sql_error(self):
        self.conn.execute.side_effect = DBAPIError('select', {}, ValueError())
        with self.assertRaises(DBAPIError):
            self.store.search(self.embedding, 1, 'r')

    def test_validation(self):
        with self.assertRaises(ValueError): vector_literal([float('nan')],1)
        with self.assertRaises(ValueError): vector_literal([1],2)
        with self.assertRaises(ValueError): validate_scope('jira','')

if __name__ == '__main__': unittest.main()
