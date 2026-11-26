import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from services.agent.phase13_source_analysis import answer

class SourceTests(unittest.TestCase):
    def test_routes(self):
        with TemporaryDirectory() as d:
            p=Path(d)/'Factory.java'
            p.write_text('''public class Factory {
    protected boolean eligible(String beanName) {
        return beanName.isEmpty();
    }
    public boolean caller(String beanName) {
        return Factory.this.eligible(beanName);
    }
    // eligible(fake);
}
''')
            for module in ('app','framework-docs'):
                folder=Path(d)/module/'src'/'main'/'java'; folder.mkdir(parents=True)
                (folder/'Api.java').write_text('@Controller\npublic class Api {}\n')
            def ask(q): return answer(q,d,threshold=0)
            r=ask('Analyze the impact of changing the eligible(String beanName) method in Factory.java. Identify direct callers.')
            self.assertEqual(r['target_method'],'eligible')
            self.assertEqual(r['direct_caller_candidates'][0]['method'],'caller')
            self.assertEqual(r['direct_caller_candidates'][0]['line'],6)
            self.assertFalse(r['impact_verified'])
            self.assertEqual(ask('Trace Factory.missing() with source evidence')['status'],'SYMBOL_NOT_FOUND_IN_SEARCH')
            self.assertEqual(ask('Analyze the impact of beanName')['attribute'],'beanName')
            components=ask('Identify controllers, services and repositories')['components']
            self.assertEqual(len(components),1)
            self.assertEqual(components[0]['file'],'app/src/main/java/Api.java')
            self.assertIsNone(ask('Trace Factory.eligible() with JIRA history'))

    def test_cache_and_test_evidence(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            p=root/'Factory.java'
            p.write_text('class Factory {\n public void run(String beanName) {\n consume(beanName);\n }\n}')
            t=root/'src'/'test'/'java'; t.mkdir(parents=True)
            (t/'ImportOnly.java').write_text('import demo.Factory;\nclass ImportOnly {}')
            (t/'Actual.java').write_text('class Actual {\n public void testRun() {\n new Factory().run("x");\n }\n}')
            q='Trace the beanName parameter through Factory.run() with source evidence.'
            first=answer(q,d,threshold=0)
            self.assertEqual(first['parameter_argument_candidates'][0]['callee'],'consume')
            self.assertTrue(all('ImportOnly' not in x['file'] for x in first['related_test_candidates']))
            second=answer(q,d,threshold=0)
            self.assertGreater(second['source_cache_hits'],0)
            p.write_text('class Factory {\n public void changed() {}\n}')
            self.assertEqual(answer(q,d,threshold=0)['status'],'SYMBOL_NOT_FOUND_IN_SEARCH')

if __name__=='__main__': unittest.main()
