"""Phase 11: read-only backend evidence contract parity checks.

This verifies the contracts consumed by IntelliJ; it does not simulate the Web UI.
"""
import argparse
import datetime
import json
import pathlib
import time
import urllib.error
import urllib.request


def post(base, route, payload, timeout):
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(base.rstrip('/') + route, data=data,
                                 headers={'Content-Type': 'application/json', 'Accept': 'application/json'}, method='POST')
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            body = res.read().decode('utf-8')
            return json.loads(body), round((time.perf_counter()-start)*1000), None
    except Exception as exc:
        return None, round((time.perf_counter()-start)*1000), str(exc)


def stream(base, payload, timeout):
    req = urllib.request.Request(base.rstrip('/') + '/api/investigations/events',
                                 data=json.dumps(payload).encode('utf-8'),
                                 headers={'Content-Type': 'application/json', 'Accept': 'text/event-stream'}, method='POST')
    start = time.perf_counter()
    events = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            event = None
            chunks = []
            for raw in res:
                line = raw.decode('utf-8', 'replace').rstrip('\r\n')
                if line.startswith('event:'):
                    event = line[6:].strip()
                elif line.startswith('data:'):
                    chunks.append(line[5:].strip())
                elif not line:
                    if event:
                        events.append({'event': event, 'data': json.loads('\n'.join(chunks)) if chunks else {}})
                    event, chunks = None, []
            if event:
                events.append({'event': event, 'data': json.loads('\n'.join(chunks)) if chunks else {}})
        return events, round((time.perf_counter()-start)*1000), None
    except Exception as exc:
        return events, round((time.perf_counter()-start)*1000), str(exc)


def normalized(obj):
    """Ignore only run-specific metadata, not evidence/answer fields."""
    if isinstance(obj, dict):
        return {k: normalized(v) for k, v in sorted(obj.items()) if k not in {'run_id', 'generated_at', 'timestamp'}}
    if isinstance(obj, list):
        return [normalized(x) for x in obj]
    return obj


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base-url', default='http://127.0.0.1:8081')
    ap.add_argument('--project-path', required=True)
    ap.add_argument('--questions-file', default=None)
    ap.add_argument('--output', default='phase11_parity_results.json')
    ap.add_argument('--timeout', type=int, default=240)
    args = ap.parse_args()
    questions = ['Explain the execution flow of CustomerService.replace()',
                 'Trace CustomerId from XML to the database column',
                 'Which classes participate in customer CRUD operations?']
    if args.questions_file:
        source = json.loads(pathlib.Path(args.questions_file).read_text(encoding='utf-8'))
        questions = source['questions'] if isinstance(source, dict) else source
    results = []
    for i, question in enumerate(questions, 1):
        payload = {'query': question, 'project_path': args.project_path}
        direct, direct_ms, direct_err = post(args.base_url, '/api/knowledge-agent/ask', payload, args.timeout)
        analysed, analysed_ms, analysed_err = post(args.base_url, '/api/investigations/analyse', payload, args.timeout)
        events, stream_ms, stream_err = stream(args.base_url, payload, args.timeout)
        snapshots = [e['data'].get('result') for e in events if e['event'] == 'STATE_SNAPSHOT']
        event_names = [e['event'] for e in events]
        checks = {
            'direct_ask_success': direct_err is None and isinstance(direct, dict),
            'analyse_success': analysed_err is None and isinstance(analysed, dict),
            'stream_success': stream_err is None and bool(snapshots),
            'stream_finished': 'RUN_FINISHED' in event_names and 'RUN_ERROR' not in event_names,
            'analyse_result_contract': isinstance(analysed, dict) and isinstance(analysed.get('result'), dict),
            'stream_result_contract': bool(snapshots) and isinstance(snapshots[-1], dict),
        }
        # Three requests execute independently; text can differ for LLM-generated answers.
        # Check structural evidence keys without declaring semantic equivalence.
        if isinstance(direct, dict) and isinstance(analysed, dict) and isinstance(analysed.get('result'), dict):
            checks['direct_analyse_field_parity'] = set(direct) == set(analysed['result'])
        if isinstance(analysed, dict) and isinstance(analysed.get('result'), dict) and snapshots and isinstance(snapshots[-1], dict):
            checks['analyse_stream_field_parity'] = set(analysed['result']) == set(snapshots[-1])
        results.append({'id': i, 'question': question, 'checks': checks, 'passed': all(checks.values()),
                        'timings_ms': {'ask': direct_ms, 'analyse': analysed_ms, 'stream': stream_ms},
                        'errors': {'ask': direct_err, 'analyse': analysed_err, 'stream': stream_err},
                        'response_sources': {'ask': direct.get('source') if isinstance(direct, dict) else None,
                                             'analyse': analysed.get('result', {}).get('source') if isinstance(analysed, dict) and isinstance(analysed.get('result'), dict) else None,
                                             'stream': snapshots[-1].get('source') if snapshots and isinstance(snapshots[-1], dict) else None},
                        'events': event_names})
        print(f"[{i}/{len(questions)}] {'PASS' if results[-1]['passed'] else 'FAIL'} {question[:75]}", flush=True)
    report = {'suite': 'phase11_backend_evidence_contract', 'generated_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'project_path': args.project_path, 'base_url': args.base_url, 'passed': sum(r['passed'] for r in results),
              'total': len(results), 'results': results,
              'limitations': ['Backend contract parity is not IntelliJ/Web rendered UI parity.',
                              'Matching JSON keys is not proof of identical answers or semantic accuracy.',
                              'The supplied Web static JS did not expose these API routes; browser path needs manual verification.',
                              'Independent LLM requests may produce different text.']}
    pathlib.Path(args.output).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    print(f"Report: {args.output} ({report['passed']}/{report['total']} passed)")
    return 0 if report['passed'] == report['total'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
