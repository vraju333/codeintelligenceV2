import unittest
from sqlalchemy.exc import DBAPIError
from services.retrieval.vector_store import FallbackVectorSearch, StaleIndexError, vector_literal, validate_scope

class Store:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, 0
    def search(self, *args):
        self.calls += 1
        if self.error: raise self.error
        return self.result

class Tests(unittest.TestCase):
    def test_empty_no_fallback(self):
        f = Store(['wrong']); self.assertEqual(FallbackVectorSearch(Store([]),f).search([],1,'r'),([], 'pgvector')); self.assertEqual(f.calls,0)
    def test_connection_fallback(self):
        e = DBAPIError('select',{},Exception(),connection_invalidated=True)
        self.assertEqual(FallbackVectorSearch(Store(error=e),Store(['hit'])).search([],1,'r'),(['hit'],'faiss'))
    def test_stale_no_fallback(self):
        with self.assertRaises(StaleIndexError): FallbackVectorSearch(Store(error=StaleIndexError()),Store([])).search([],1,'r')
    def test_sql_error_no_fallback(self):
        with self.assertRaises(DBAPIError): FallbackVectorSearch(Store(error=DBAPIError('select',{},Exception())),Store([])).search([],1,'r')
    def test_validation(self):
        with self.assertRaises(ValueError): vector_literal([float('nan')],1)
        with self.assertRaises(ValueError): vector_literal([1],2)
        with self.assertRaises(ValueError): validate_scope('jira','')

if __name__ == '__main__': unittest.main()
