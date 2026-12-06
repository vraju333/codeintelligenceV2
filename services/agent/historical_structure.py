"""Historical syntax ownership, based on each side of a Git patch."""
import ast
import re
import warnings
from functools import lru_cache
from pathlib import PurePosixPath


def spans(source, suffix, qualified=False):
    if suffix == '.py':
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message=r".*invalid escape sequence.*", category=SyntaxWarning)
                warnings.filterwarnings("ignore", message=r".*invalid escape sequence.*", category=DeprecationWarning)
                tree = ast.parse(source)
        except SyntaxError:
            return []
        return [(n.name, n.lineno, n.end_lineno, n.body[0].lineno) for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.body]
    if suffix not in ('.java', '.scala'):
        return []
    from tree_sitter import Language, Parser
    if suffix == '.java':
        import tree_sitter_java as grammar
    else:
        import tree_sitter_scala as grammar
    tree = Parser(Language(grammar.language())).parse(source.encode('utf-8'))
    result = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type not in ('method_declaration','constructor_declaration','function_definition','function_declaration') or node.has_error:
            continue
        name = node.child_by_field_name('name')
        body = node.child_by_field_name('body')
        if name is not None and body is not None:
            owners = []
            parent = node.parent
            while parent is not None:
                if parent.type in ('class_declaration','interface_declaration','enum_declaration','record_declaration','class_definition','object_definition','trait_definition'):
                    owner = parent.child_by_field_name('name')
                    if owner is not None: owners.append(owner.text.decode('utf-8'))
                parent = parent.parent
            method = name.text.decode('utf-8')
            identity = '.'.join(list(reversed(owners))+[method])
            result.append((name.text.decode('utf-8'), node.start_point.row+1, node.end_point.row+1, body.start_point.row+1) + ((identity,) if qualified else ()))
    return result


def annotate(project, sha, diff, git, source_spans=None, *, qualified=False):
    """Yield existing evidence tuples with explicit syntax ownership in hunk metadata."""
    @lru_cache(maxsize=64)
    def load(revision, path):
        if source_spans is not None:
            return source_spans(revision, path)
        return spans(git(project, 'show', revision+':'+path), PurePosixPath(path).suffix, qualified)
    old = new = None
    hunk = ''
    before = after = 0
    for line in diff.splitlines():
        if line.startswith('diff --git '):
            old = new = None; hunk = ''
        elif line.startswith('rename from '):
            old = line[len('rename from '):]
        elif line.startswith('rename to '):
            new = line[len('rename to '):]
            if old and new:
                yield new, '[CI_RENAME]', '+'+old+' -> '+new
        elif line.startswith('--- '):
            old = line[6:] if line.startswith('--- a/') else None
        elif line.startswith('+++ '):
            new = line[6:] if line.startswith('+++ b/') else None
        elif line.startswith('@@'):
            hunk = line
            m = re.match(r'@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@',line)
            if m: before, after = map(int,m.groups())
        elif hunk and line.startswith(('+','-')):
            added = line[0]=='+'
            path = new if added else old
            number = after if added else before
            if added: after += 1
            else: before += 1
            if not path: continue
            revision = sha if added else sha+'^'
            candidates = [s for s in load(revision,path) if s[1]<=number<=s[2]]
            tag = ''
            if candidates:
                span = min(candidates,key=lambda s:s[2]-s[1])
                name,start,end,body = span[:4]
                tag = ' [CI_AST_'+('BODY' if number>body else 'DECL')+':'+name+']'
                if len(span)>4: tag += ' [CI_AST_OWNER:'+span[4]+']'
            yield new or old,hunk+tag,line
