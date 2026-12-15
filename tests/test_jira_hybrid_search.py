import unittest
from unittest.mock import patch
from types import SimpleNamespace
from services.agent.jira_requirement_search import rank,date_key
class HybridTest(unittest.TestCase):
    def test_semantic_and_dates(self):
        import sys
        model=SimpleNamespace(embed_query=lambda q:[1,0],embed_documents=lambda texts:[[1,0],[0,1],[1,0]])
        rows=[dict(jira_id='A-1',summary='flexible memory',created='2020-01-01T00:00:00Z'),dict(jira_id='A-2',summary='unrelated'),dict(jira_id='A-3',summary='incremental allocation',created='2024-01-01T00:00:00Z')]
        with patch.dict(sys.modules,{'services.retrieval.shared_embeddings':SimpleNamespace(shared_embeddings=lambda:model)}):
            hits=rank('dynamic allocation',rows)
        self.assertEqual([r['jira_id'] for r in sorted(hits,key=date_key,reverse=True)],['A-3','A-1'])
    def test_unknown_date_last(self):
        self.assertLess(date_key({}),date_key({'created':'2020-01-01T00:00:00Z'}))
if __name__=='__main__': unittest.main()
