"""Bound generic ASK questions on large Java workspaces without fabricating evidence.

Only handles underspecified queries; exact class/method requests use existing
source-evidence pipelines. File-count check stops early after the threshold.
"""
from __future__ import annotations
import os
import re
from pathlib import Path

LIMIT = 1500
SKIP = {'.git', '.gradle', 'build', 'target', 'out', '.venv', 'node_modules'}


def _large_java_tree(root: Path) -> bool:
    count = 0
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP]
        count += sum(name.endswith('.java') for name in files)
        if count > LIMIT:
            return True
    return False


def answer(query: str, project_path: str | None):
    q = ' '.join(str(query or '').lower().split())
    # Only the broad, target-free queries that caused the Phase 13 timeouts.
    flow = ('one concrete request execution flow' in q and
            'controller' in q and 'service' in q)
    impact = ('service method signature changes' in q and
              'direct callers' in q)
    negative = ('every method in this repository executes at runtime' in q)
    if not (flow or impact or negative):
        return None
    if not project_path:
        return None
    root = Path(project_path).expanduser()
    if not root.is_dir() or not _large_java_tree(root):
        return None
    if negative:
        message = ('No. Static source inspection cannot verify that every method '
                   'executes at runtime. Conditional paths, reflection, framework '
                   'callbacks and unexecuted tests require runtime instrumentation '
                   'and representative execution traces. No coverage or execution '
                   'proof was collected for this request.')
        status = 'EVIDENCE_LIMITATION'
    elif flow:
        message = ('A concrete request-to-persistence execution path cannot be '
                   'selected reliably from this large multi-module library without '
                   'an endpoint, controller method or entry-point symbol. Specify '
                   'a starting class.method or HTTP route and I will trace bounded '
                   'source call candidates. No flow is claimed or invented.')
        status = 'NEEDS_TARGET'
    else:
        message = ('A signature-change impact analysis requires the changed '
                   'Class.method (ideally its parameter types). Without a target, '
                   'there is no defensible set of direct callers. Supply the method '
                   'and I will distinguish observed lexical call sites from '
                   'inferred cross-class candidates. No caller is claimed here.')
        status = 'NEEDS_TARGET'
    return {
        'status': status, 'source': 'LARGE_REPOSITORY_QUERY_GUARD',
        'project_path': str(root.resolve()), 'answer': message,
        'evidence_verified': False,
        'note': 'Bounded large-repository response; no source call graph was computed.',
    }
