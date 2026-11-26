"""CodeIntelligence repository API validation (stdlib only)."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import statistics
import sys
import time
import urllib.error
import urllib.request


def request(base, route, payload=None, timeout=120):
    url = base.rstrip('/') + route
    data = None if payload is None else json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'}, method='POST' if payload is not None else 'GET')
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read()
            status = response.status
        try:
            value = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            value = {'raw': body.decode('utf-8', errors='replace')[:1000]}
        return {'ok': 200 <= status < 300, 'status': status, 'duration_ms': round((time.perf_counter()-start)*1000), 'data': value}
    except urllib.error.HTTPError as exc:
        return {'ok': False, 'status': exc.code, 'duration_ms': round((time.perf_counter()-start)*1000), 'error': exc.read(1000).decode('utf-8', errors='replace')}
    except Exception as exc:
        return {'ok': False, 'status': None, 'duration_ms': round((time.perf_counter()-start)*1000), 'error': str(exc)}


def extract_text(obj):
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        preferred = ('answer', 'analysis', 'summary', 'result', 'response', 'message', 'explanation')
        values = [extract_text(obj[k]) for k in preferred if k in obj]
        return '\n'.join(v for v in values if v) or json.dumps(obj, ensure_ascii=False, default=str)
    if isinstance(obj, list):
        return '\n'.join(extract_text(x) for x in obj)
    return ''


def repo_inventory(path, extension):
    ignored = {'.git', '.venv', 'venv', 'node_modules', 'target', 'build', '__pycache__', '.idea', 'dist'}
    count = 0
    bytes_total = 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in ignored]
        for filename in files:
            if filename.endswith(extension):
                p = Path(root) / filename
                try:
                    bytes_total += p.stat().st_size
                    count += 1
                except OSError:
                    pass
    return {'source_files': count, 'source_bytes': bytes_total}


def add(results, name, passed, **details):
    results.append({'name': name, 'status': 'PASS' if passed else 'FAIL', **details})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8081')
    parser.add_argument('--java-project', help='Absolute path to indexed Java repository')
    parser.add_argument('--python-project', help='Absolute path to indexed Python repository')
    parser.add_argument('--register', action='store_true', help='Explicitly register/index repos (can modify backend state)')
    parser.add_argument('--repeat', type=int, default=2, help='Repeated queries per case')
    parser.add_argument('--timeout', type=int, default=120)
    parser.add_argument('--output', default='repository_results.json')
    args = parser.parse_args()
    if not args.java_project and not args.python_project:
        parser.error('Provide --java-project and/or --python-project')
    if args.repeat < 1 or args.repeat > 10:
        parser.error('--repeat must be between 1 and 10')
    results = []
    projects = {}
    for lang, raw, suffix in [('java', args.java_project, '.java'), ('python', args.python_project, '.py')]:
        if not raw:
            continue
        p = Path(raw).expanduser().resolve()
        if not p.is_dir():
            add(results, f'{lang}: repository exists', False, path=str(p))
            continue
        inv = repo_inventory(p, suffix)
        projects[lang] = {'path': str(p), **inv}
        add(results, f'{lang}: repository inventory', inv['source_files'] > 0, **inv)
    health = request(args.base_url, '/openapi.json', timeout=min(args.timeout, 30))
    add(results, 'backend API available', health['ok'], http_status=health['status'], elapsed_ms=health['duration_ms'], error=health.get('error'))
    if not health['ok']:
        finish(args, projects, results)
        return
    if args.register:
        for lang, info in projects.items():
            r = request(args.base_url, '/api/projects/register', {'project_path': info['path']}, args.timeout)
            add(results, f'{lang}: register/index', r['ok'], http_status=r['status'], elapsed_ms=r['duration_ms'], error=r.get('error'))
    cases = {
        'java': [
            ('architecture', 'Identify the main controllers, services and repositories in this project, with source file evidence.'),
            ('flow', 'Explain one concrete request execution flow through controller, service and persistence, citing source files.'),
            ('impact', 'If a service method signature changes, identify direct callers and distinguish verified calls from possible impacts.'),
            ('negative', 'Is there verified evidence that every method in this repository executes at runtime? Explain evidence limits.'),
        ],
        'python': [
            ('architecture', 'Identify the main API routes, services and data access modules in this Python project, with source evidence.'),
            ('flow', 'Trace a concrete Python endpoint or entry point to its called functions, with source file evidence.'),
            ('impact', 'If a function signature changes, identify direct importers or callers and distinguish verified references from possible impacts.'),
            ('negative', 'Is there verified evidence that all Python imports and dynamic calls execute at runtime? Explain evidence limits.'),
        ],
    }
    if 'java' in projects and (Path(projects['java']['path']) / 'spring-beans').is_dir():
        cases['java'] += [
            ('target_flow', 'Trace AbstractBeanFactory.doGetBean() execution flow with source paths and line numbers.'),
            ('target_method', 'Analyze the impact of changing the isEligibleAspectBean(String beanName) method in AnnotationAwareAspectJAutoProxyCreator.java. Identify its direct callers, downstream affected methods, dependent classes, and related regression tests. Include source file paths and line numbers.'),
            ('target_attribute', 'Analyze the impact of beanName in the Spring Framework repository. Identify source locations, methods that read or modify it, downstream dependencies, and related tests. Include file paths and line numbers.'),
            ('target_dataflow', 'Trace the beanName parameter through AbstractBeanFactory.doGetBean() into called methods. Distinguish reads, writes and cross-method data flow with source lines.'),
            ('target_regression', 'Identify regression test candidates for AnnotationAwareAspectJAutoProxyCreator.isEligibleAspectBean(String beanName), with source evidence.'),
            ('invalid_symbol', 'Trace AbstractBeanFactory.phase13NonexistentMethodX927() with source evidence. Report if not found.'),
        ]
    for lang, info in projects.items():
        # Explicit selection is needed for backend project context; selection does not reindex.
        selection = request(args.base_url, '/api/projects/select', {'project_path': info['path']}, args.timeout)
        add(results, f'{lang}: project selection', selection['ok'], http_status=selection['status'], elapsed_ms=selection['duration_ms'], error=selection.get('error'))
        if not selection['ok']:
            continue
        for case_name, query in cases[lang]:
            print(f'Running {lang}: {case_name}', flush=True)
            durations = []
            samples = []
            for attempt in range(args.repeat):
                r = request(args.base_url, '/api/knowledge-agent/ask', {'query': query, 'project_path': info['path']}, args.timeout)
                durations.append(r['duration_ms'])
                answer = extract_text(r.get('data')) if r['ok'] else ''
                samples.append({'status': r['status'], 'elapsed_ms': r['duration_ms'], 'response_chars': len(answer), 'excerpt': answer[:900], 'response': r.get('data'), 'query': query, 'error': r.get('error')})
            ok = all(s['status'] == 200 and s['response_chars'] >= 30 for s in samples)
            add(results, f'{lang}: {case_name} API response', ok, median_ms=round(statistics.median(durations)), max_ms=max(durations), attempts=samples)
            for sample in samples:
                data = sample.get('response')
                if not isinstance(data, dict) or sample['status'] != 200:
                    continue
                state = data.get('status')
                if case_name.startswith('target_') or case_name == 'invalid_symbol':
                    expected = {'target_flow':'doGetBean','target_method':'isEligibleAspectBean','target_dataflow':'doGetBean','target_regression':'isEligibleAspectBean','invalid_symbol':'phase13NonexistentMethodX927'}.get(case_name)
                    route_ok = data.get('source') == 'PHASE13_BOUNDED_SOURCE' and (data.get('target_method') == expected if expected else data.get('attribute') == 'beanName')
                    route_ok = route_ok and (state == 'SYMBOL_NOT_FOUND_IN_SEARCH' if case_name == 'invalid_symbol' else state == 'PARTIAL_SOURCE_EVIDENCE')
                    add(results, f'{lang}: {case_name} routing', route_ok, response_status=state)
                if case_name in ('target_method','target_regression'):
                    found = any(x.get('method') == 'isEligibleBean' and 'isEligibleAspectBean(beanName)' in x.get('statement','') for x in data.get('qualified_caller_evidence',[]))
                    add(results, f'{lang}: {case_name} known Spring caller', found)
                if case_name == 'target_dataflow':
                    found = any(x.get('callee') == 'getSingleton' and x.get('argument_index') == 0 and x.get('formal_parameter_candidate') is False for x in data.get('parameter_argument_candidates',[]))
                    add(results, f'{lang}: known argument observation', found)
                if data.get('source') == 'PHASE13_BOUNDED_SOURCE':
                    checked=0; errors=[]; root=Path(info['path']).resolve()
                    for group in ('components','declarations','qualified_caller_evidence','outgoing_calls','direct_caller_candidates','attribute_references','parameter_references','parameter_argument_candidates','related_test_candidates'):
                        for item in data.get(group, []):
                            try:
                                path=(root/item['file']).resolve(); path.relative_to(root)
                                lines=path.read_text(encoding='utf-8').splitlines(); n=item['line']
                                if n<1 or lines[n-1].strip()!=item['statement']: raise ValueError('source mismatch')
                                checked+=1
                            except (OSError,ValueError,IndexError,KeyError) as exc: errors.append(str(exc))
                    if checked or errors: add(results,f'{lang}: {case_name} source lines',not errors,checked=checked,errors=errors)
                    limit=3 if case_name=='invalid_symbol' else 10 if case_name=='architecture' else 15
                    add(results,f'{lang}: {case_name} latency',sample['elapsed_ms']<=limit*1000,target_seconds=limit,elapsed_ms=sample['elapsed_ms'])
            if ok:
                results.append({'name': f'{lang}: {case_name} semantic/source accuracy', 'status': 'MANUAL_REVIEW', 'reason': 'Source line checks do not establish symbol binding, graph completeness or test coverage'})
            finish(args, projects, results, final=False)
        if lang == 'java' and (Path(info['path']) / 'spring-beans').is_dir():
            query = 'Trace AbstractBeanFactory.phase13NonexistentMethodX927() with source evidence.'
            def probe(_):
                return request(args.base_url, '/api/knowledge-agent/ask', {'query':query,'project_path':info['path']}, args.timeout)
            with ThreadPoolExecutor(max_workers=3) as pool:
                probes = list(pool.map(probe, range(3)))
            add(results, 'java: concurrent missing-method requests', all(x['ok'] and isinstance(x.get('data'),dict) and x['data'].get('status')=='SYMBOL_NOT_FOUND_IN_SEARCH' and x['duration_ms']<=3000 for x in probes), attempts=probes)
    finish(args, projects, results)


def finish(args, projects, results, final=True):
    report = {
        'suite': 'repository_validation',
        'generated_at': dt.datetime.now(dt.timezone.utc).isoformat(),
        'base_url': args.base_url,
        'projects': projects,
        'indexing_performed': args.register,
        'passed': sum(x['status'] == 'PASS' for x in results),
        'failed': sum(x['status'] == 'FAIL' for x in results),
        'manual_review': sum(x['status'] == 'MANUAL_REVIEW' for x in results),
        'results': results,
        'limitations': [
            'No automatic ground-truth accuracy score: review excerpts against source code.',
            'Read-only unless --register is specified; existing indexes may be stale.',
            'Performance timings include backend processing and external model/provider latency.',
            'Three concurrent missing-symbol requests only; no general load, memory or recovery benchmark.',
            'Do not interpret API success as validated call-graph or impact correctness.',
        ],
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    print(f"Repository validation: {report['passed']} PASS, {report['failed']} FAIL, {report['manual_review']} MANUAL_REVIEW. Report: {out}")
    if final and report['failed']:
        sys.exit(1)


if __name__ == '__main__':
    main()
