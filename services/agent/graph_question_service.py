"""Read-only, project-scoped graph retrieval independent of ASK answer phrasing.

LLM identifies an entity; source symbols validate it. Graph edges remain evidence-labelled.
"""
from __future__ import annotations
import json
import re
import subprocess
from pathlib import Path
from config import settings


def _graph_git(root, *args):
    """Decode Git output explicitly, independent of Windows locale."""
    proc = subprocess.run(["git", "-C", str(root), *args],
                          capture_output=True, encoding="utf-8", errors="replace",
                          timeout=25, check=False)
    if proc.returncode or proc.stdout is None:
        raise ValueError("Git graph evidence unavailable: " + (proc.stderr or "")[:350])
    return proc.stdout



def _symbols(root: Path):
    """Conservative source symbol inventory; no cross-project global lookup."""
    attrs, methods = set(), set()
    paths = _graph_git(root, 'ls-files', '-z', '--', '*.java').split('\0') if (root / '.git').exists() else [str(p.relative_to(root)) for p in (root / 'src').rglob('*.java')]
    for rel in filter(None, paths):
        path = (root / rel).resolve()
        if not path.is_relative_to(root):
            continue
        try:
            body = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        # This inventory is a lexical candidate, NOT a verified Java symbol table.
        for name in re.findall(r'\b(?:private|public|protected)\s+(?:(?:static|final|volatile|transient)\s+)*(?:[\w<>?,\[\].]+)\s+([A-Za-z_$][\w$]*)\s*(?:=|;)', body):
            attrs.add(name)
        for name in re.findall(r'\b(?:public|private|protected)\s+(?:(?:static|final|synchronized)\s+)*(?:[\w<>?,\[\].]+)\s+([A-Za-z_$][\w$]*)\s*\(', body):
            methods.add(f'{path.stem}.{name}')
    return attrs, methods


def _llm_choice(question: str, attrs: set[str], methods: set[str]):
    """LLM is an intent/entity resolver only; it cannot generate graph evidence."""
    try:
        from services.agent.knowledge_agent_service import KnowledgeAgentService
        model = KnowledgeAgentService._build_model()
        instruction = ('Return ONLY JSON {"subject_type":"attribute|method|unknown","subject":"..."}. '
                       'Identify the main source-code symbol being asked about. Never invent a symbol. '
                       'Prefer a symbol from the supplied project inventory. '
                       'If none match, return unknown. Question: ' + json.dumps(question) +
                       '\nKnown attributes: ' + json.dumps(sorted(attrs)[:350]) +
                       '\nKnown methods: ' + json.dumps(sorted(methods)[:350]))
        reply = model.invoke(instruction)
        raw = str(getattr(reply, 'content', reply)).strip()
        if raw.startswith('```'):
            raw = raw.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
        data = json.loads(raw)
        return str(data.get('subject_type') or ''), str(data.get('subject') or '')
    except Exception:
        return '', ''


def ticket_graph(ticket, trace):
    """Historical associations only; never assert current calls or dataflow."""
    nodes, edges = {}, []
    def node(id, label, kind):
        nodes.setdefault(id, {'id': id, 'label': label, 'kind': kind})
        return id
    def edge(a, b, status):
        item = {'from': a, 'to': b, 'status': status}
        if item not in edges:
            edges.append(item)
    anchor = node('jira:' + ticket, ticket, 'jira')
    for commit in trace.get('commits', []):
        sha = commit.get('sha')
        if not sha:
            continue
        cid = node('commit:' + sha, sha[:12] + ' — ' + commit.get('subject', ''), 'commit')
        edge(anchor, cid, 'EXPLICIT_COMMIT_TICKET_LINK')
        for item in commit.get('java_files', []):
            file = item.get('file')
            if not file:
                continue
            fid = node('historical-file:' + sha + ':' + file, file, 'file')
            edge(cid, fid, 'HISTORICAL_CHANGED_FILE')
            for method in item.get('changed_methods', []):
                name = method.get('method')
                if name:
                    mid = node(fid + ':' + name, Path(file).stem + '.' + name, 'method')
                    edge(fid, mid, 'HISTORICAL_METHOD_CHANGE_CANDIDATE')
    return {'nodes': list(nodes.values()), 'edges': edges}


def file_history_graph(root, question):
    """Resolve a file entity against tracked paths, then show bounded local history."""
    from services.agent.ask_workspace_gate import JIRA_KEY
    names = set(re.findall(r'[\w$.-]+\.java\b', question, re.I))
    if len(names) != 1:
        return None
    name = next(iter(names))
    try:
        paths = [p for p in _graph_git(root, 'ls-files', '--', '*.java').splitlines()
                 if Path(p).name == name]
    except (ValueError, OSError, subprocess.SubprocessError):
        return {'status': 'GIT_UNAVAILABLE', 'predictive_impact_graph': {'nodes': [], 'edges': []},
                'graph_warnings': ['Unable to read tracked files from selected repository.']}
    if len(paths) != 1:
        return {'status': 'NOT_RESOLVED', 'predictive_impact_graph': {'nodes': [], 'edges': []},
                'graph_warnings': ['File missing or ambiguous in selected repository.']}
    path = paths[0]
    anchor = 'file:' + path
    nodes = {anchor: {'id': anchor, 'label': path, 'kind': 'file', 'file': path}}
    edges = []
    try:
        history = _graph_git(root, 'log', '--all', '-n', '20', '--format=%H%x09%s%x09%B%x00', '--', path)
    except (ValueError, OSError, subprocess.SubprocessError):
        return {'status': 'GIT_UNAVAILABLE', 'graph_subject': path, 'graph_subject_type': 'file',
                'predictive_impact_graph': {'nodes': list(nodes.values()), 'edges': []},
                'graph_warnings': ['Unable to read local file history.']}
    for row in history.split('\x00'):
        parts = row.strip().split('\t', 2)
        if len(parts) != 3 or not re.fullmatch(r'[0-9a-f]{40}', parts[0]):
            continue
        sha, subject, message = parts
        cid = 'commit:' + sha
        nodes[cid] = {'id': cid, 'label': sha[:12] + ' — ' + subject, 'kind': 'commit'}
        edges.append({'from': cid, 'to': anchor, 'status': 'HISTORICAL_CHANGED_FILE'})
        for key in dict.fromkeys(k.upper() for k in JIRA_KEY.findall(message)):
            jid = 'jira:' + key
            nodes[jid] = {'id': jid, 'label': key, 'kind': 'jira'}
            edges.append({'from': jid, 'to': cid, 'status': 'EXPLICIT_COMMIT_TICKET_LINK'})
    return {'status': 'FOUND' if edges else 'PARTIAL_MATCH', 'graph_subject': path,
            'graph_subject_type': 'file', 'graph_project_path': str(root),
            'predictive_impact_graph': {'nodes': list(nodes.values()), 'edges': edges},
            'graph_warnings': ['Up to 20 local file-history commits; ticket mentions are not verified requirements or call paths.']}


def retrieve(question: str, project_path: str | None, db):
    root = Path(project_path or getattr(settings, 'JAVA_PROJECT_PATH', '') or '').resolve()
    if not root.is_dir() or not ((root / 'src').is_dir() or (root / '.git').exists()):
        return {'status': 'PROJECT_UNAVAILABLE', 'graph_subject': '', 'predictive_impact_graph': {'nodes': [], 'edges': []},
                'graph_warnings': ['Selected project source directory unavailable; no cross-project fallback.']}
    from services.agent.ask_workspace_gate import JIRA_KEY, foreign_jira_guard
    tickets = list(dict.fromkeys(x.upper() for x in JIRA_KEY.findall(question)))
    if len(tickets) == 1 and project_path:
        ticket = tickets[0]
        blocked = foreign_jira_guard(db, question, project_path)
        from services.agent.jira_commit_trace_service import JiraCommitTraceService
        try:
            trace = JiraCommitTraceService(str(root)).analyse(ticket)
        except (ValueError, OSError, subprocess.SubprocessError):
            trace = {'commits': []}
        if blocked is not None and not trace.get('commits'):
            return {'status': 'NOT_RESOLVED', 'predictive_impact_graph': {'nodes': [], 'edges': []}, 'graph_warnings': [blocked['answer']]}
        graph = ticket_graph(ticket, trace)
        return {'status': 'FOUND' if graph['edges'] else 'PARTIAL_MATCH', 'graph_subject': ticket,
                'graph_subject_type': 'jira', 'graph_project_path': str(root), 'predictive_impact_graph': graph,
                'graph_warnings': ['Historical Git associations only; current source, call paths and execution are not verified.']}
    try:
        file_graph = file_history_graph(root, question)
        if file_graph is not None:
            return file_graph
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    try:
        attrs, methods = _symbols(root)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {'status': 'SEARCH_INCOMPLETE', 'predictive_impact_graph': {'nodes': [], 'edges': []}, 'graph_warnings': ['Source inventory unavailable.']}
    # Fast exact matching against project symbols; no fixed English question templates.
    words = set(re.findall(r'[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?', question))
    attribute_hits = [x for x in attrs if x in words]
    if not attribute_hits:
        normalized = {' '.join(question.casefold().split())}
        tokens = re.findall(r'[A-Za-z_$][\w$]*', question)
        normalized.update(''.join(tokens[i:j]).casefold() for i in range(len(tokens)) for j in range(i+1, min(len(tokens), i+6)+1))
        attribute_hits = [x for x in attrs if x.replace('_', '').casefold() in normalized]
    method_hits = [x for x in methods if x in words]
    kind, subject = '', ''
    if len(attribute_hits) + len(method_hits) == 1:
        kind = 'attribute' if attribute_hits else 'method'
        subject = (attribute_hits or method_hits)[0]
    else:
        kind, subject = _llm_choice(question, attrs, methods)
    # A model-proposed symbol MUST match the indexed project's source inventory.
    if kind == 'attribute':
        subject = next((x for x in attrs if x.casefold() == subject.casefold()), '')
    elif kind == 'method':
        subject = next((x for x in methods if x.casefold() == subject.casefold()), '')
    else:
        subject = ''
    if not subject:
        return {'status': 'NOT_RESOLVED', 'graph_subject': '', 'predictive_impact_graph': {'nodes': [], 'edges': []},
                'graph_warnings': ['No unambiguous project source symbol resolved. No graph relationship was invented.']}
    if kind == 'attribute':
        from routers.knowledge_agent_router import _enrich_intelligence
        # Existing AST reconciliation and project-scoped graph retrieval remain authoritative.
        evidence = _enrich_intelligence(db, question, subject, str(root))
        graph = evidence.get('predictive_impact_graph') or {'nodes': [], 'edges': []}
        if not graph.get('edges'):
            from types import SimpleNamespace
            from services.agent.direct_repository_queries import answer
            owners = {m.split('.')[0] for m in methods if m.split('.')[0] in words}
            owner = next(iter(owners)) if len(owners) == 1 else None
            refs = answer(question, str(root), intent=SimpleNamespace(intent='SOURCE_IMPACT', symbol=subject, owner=owner)) or {}
            anchor = 'attribute:' + subject
            nodes = {anchor: {'id': anchor, 'label': subject, 'kind': 'attribute'}}
            edges = []
            for row in refs.get('affected_methods', []):
                file = row['file']
                fid = 'file:' + file
                nodes[fid] = {'id': fid, 'label': file, 'kind': 'file', 'file': file}
                edge = {'from': anchor, 'to': fid, 'status': 'LEXICAL_SOURCE_REFERENCE', 'file': file, 'line': row['line']}
                if not any(e['to'] == fid for e in edges):
                    edges.append(edge)
                if row.get('method'):
                    mid = fid + ':' + row['method']
                    nodes[mid] = {'id': mid, 'label': row['class_name'] + '.' + row['method'], 'kind': 'method', 'file': file, 'line': row['line']}
                    if not any(e['to'] == mid for e in edges):
                        edges.append({'from': fid, 'to': mid, 'status': 'LEXICAL_SOURCE_REFERENCE', 'file': file, 'line': row['line']})
            graph = {'nodes': list(nodes.values()), 'edges': edges}
            return {'status': 'PARTIAL_MATCH' if edges else refs.get('status', 'NOT_RESOLVED'), 'graph_subject': subject, 'graph_subject_type': kind, 'graph_project_path': str(root), 'predictive_impact_graph': graph, 'graph_warnings': ['Lexical source references only; same-name symbols may be unrelated. No verified calls or downstream impact.', refs.get('answer', '').split('\n')[0]]}

    else:
        # Use the same javac symbol-resolved evidence as attribute graphs.
        # Method names in source inventory are lexical; only resolved CALLs become verified edges.
        from services.agent.java_ast_evidence import inspect_java_ast
        ast = inspect_java_ast(root, '')
        nodes = {'method:' + subject: {'id': 'method:' + subject, 'label': subject, 'kind': 'method'}}
        edges = []
        for call in ast.get('calls') or []:
            caller = str(call.get('method') or '')
            target = str(call.get('target') or '')
            if not caller or not target or call.get('status') != 'SYMBOL_RESOLVED':
                continue
            # Exact simple class.method suffix match, never method-name-only linkage.
            if caller != subject and not (target == subject or target.endswith('.' + subject)):
                continue
            callee = next((m for m in methods if target == m or target.endswith('.' + m)), '')
            if not callee:
                continue
            for name in (caller, callee):
                nodes.setdefault('method:' + name, {'id': 'method:' + name, 'label': name, 'kind': 'method'})
            edges.append({'from': 'method:' + caller, 'to': 'method:' + callee,
                          'status': 'AST_CALL_VERIFIED', 'file': call.get('file') or '',
                          'line': call.get('line') or 0})
        graph = {'nodes': list(nodes.values()), 'edges': edges}
    return {'status': 'FOUND', 'graph_subject': subject, 'graph_subject_type': kind,
            'graph_project_path': str(root), 'predictive_impact_graph': graph,
            'graph_warnings': [] if graph.get('edges') else ['No verified or candidate relationships returned for this subject.']}
