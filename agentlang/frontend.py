"""Token-level AL extensions and Python source generation."""

from __future__ import annotations

import ast
import tokenize
from dataclasses import asdict, dataclass
from io import StringIO


@dataclass
class Artifact:
    name: str
    filename: str
    source: str
    python: str
    symbols: dict
    private: list[str]
    locations: dict[int, int]
    declarations: list[str]

    def serialize(self):
        return asdict(self)


def fail(node, filename, message):
    raise SyntaxError(message, (filename, node.lineno, node.col_offset + 1, ""))


def parse(source: str, filename: str, fragment=False):
    """Only replace declaration tokens, never string or comment contents."""
    lines = source.splitlines(keepends=True)
    modifiers, agents = {}, set()
    first = True
    try:
        tokens = list(tokenize.generate_tokens(StringIO(source).readline))
    except (tokenize.TokenError, IndentationError) as exc:
        if isinstance(exc, IndentationError):
            exc.filename = filename
            raise
        line, col = exc.args[1]
        raise SyntaxError(exc.args[0], (filename, line, col + 1, "")) from exc

    for i, tok in enumerate(tokens[:-1]):
        if tok.type in (tokenize.INDENT, tokenize.DEDENT, tokenize.NL, tokenize.COMMENT):
            continue
        if first and tok.type == tokenize.NAME and tokens[i + 1].type == tokenize.NAME:
            word = tok.string
            row, col = tok.start
            if word in ("private", "public"):
                modifiers[row] = (word, col, tokens[i + 1].start[1])
                continue
            if word == "agent":
                agents.add(row)
                line = lines[row - 1]
                lines[row - 1] = line[:col] + "class" + line[col + 5 :]
        first = tok.type == tokenize.NEWLINE
    for row, (_, start, end) in modifiers.items():
        line = lines[row - 1]
        lines[row - 1] = line[:start] + line[end:]
    tree = ast.parse("".join(lines), filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            node.is_agent = node.lineno in agents
            if node.bases or node.keywords:
                fail(node, filename, "AL classes do not specify Python base classes")
            for member in node.body:
                if not isinstance(
                    member, (ast.FunctionDef, ast.Assign, ast.AnnAssign, ast.Pass)
                ) and not (
                    isinstance(member, ast.Expr)
                    and isinstance(member.value, ast.Constant)
                    and isinstance(member.value.value, str)
                ):
                    fail(member, filename, "Expected a field or method")
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            if node.decorator_list:
                fail(node, filename, "Decorators are not supported in AL")
        if isinstance(
            node, (ast.FunctionDef, ast.ClassDef, ast.TypeAlias, ast.Assign, ast.AnnAssign)
        ):
            node.private = modifiers.get(node.lineno, ("",))[0] == "private"
        if isinstance(node, (ast.Import, ast.ImportFrom)) and (fragment or node not in tree.body):
            fail(node, filename, "Imports belong at module scope")
        if isinstance(node, ast.ImportFrom) and node.level:
            fail(node, filename, "Use an absolute module path")
        if isinstance(
            node,
            (
                ast.AsyncFunctionDef,
                ast.AsyncFor,
                ast.With,
                ast.AsyncWith,
                ast.Await,
                ast.Match,
                ast.Lambda,
                ast.Yield,
                ast.YieldFrom,
                ast.TryStar,
                ast.Delete,
                ast.NamedExpr,
                ast.GeneratorExp,
                ast.ListComp,
                ast.DictComp,
                ast.SetComp,
                ast.Set,
                ast.AugAssign,
                ast.Assert,
            ),
        ):
            fail(node, filename, f"{type(node).__name__} is not in the AL grammar")
        if isinstance(node, (ast.arg, ast.keyword)) and (node.arg or "").startswith("_al_"):
            fail(node, filename, "The _al_ prefix is reserved for the compiler")
        if isinstance(node, ast.alias) and (node.asname or node.name).startswith("_al_"):
            fail(node, filename, "The _al_ prefix is reserved for the compiler")
        if isinstance(node, ast.Name) and node.id.startswith("_al_"):
            fail(node, filename, "The _al_ prefix is reserved for the compiler")
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name.startswith("_al_"):
            fail(node, filename, "The _al_ prefix is reserved for the compiler")

    if not fragment:
        for node in tree.body:
            if not isinstance(
                node,
                (
                    ast.Import,
                    ast.ImportFrom,
                    ast.FunctionDef,
                    ast.ClassDef,
                    ast.Assign,
                    ast.AnnAssign,
                    ast.TypeAlias,
                ),
            ):
                fail(node, filename, "Only declarations are allowed at module scope")
        return tree
    split = 0
    while split < len(tree.body) and isinstance(tree.body[split], (ast.FunctionDef, ast.ClassDef)):
        split += 1
    entry = ast.parse("def _al_entry(self, prompt, params):\n    pass").body[0]
    entry.body = tree.body[split:] or entry.body
    tree.body[split:] = [entry]
    return tree


def declarations(tree):
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            if n.name != "_al_entry":
                yield n.name, n
        elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.TypeAlias)):
            target = (
                n.targets[0]
                if isinstance(n, ast.Assign)
                else (n.name if isinstance(n, ast.TypeAlias) else n.target)
            )
            if isinstance(target, ast.Name):
                yield target.id, n


def import_specs(node):
    if isinstance(node, ast.ImportFrom):
        yield node.module, [(a.name, a.asname) for a in node.names]
    else:
        for alias in node.names:
            yield alias.name, [(None, alias.asname)]


def generate(tree, filename, fragment=False):
    """Emit ordinary Python definitions and calls. Dispatch imports per Session."""
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef) and getattr(n, "is_agent", False):
            n.bases = [ast.Name("_al_agent", ast.Load())]
    body = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not fragment:
            node.decorator_list.append(ast.Name("_al_register_class", ast.Load()))
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for path, items in import_specs(node):
                new = ast.parse(f"_al_import({path!r}, {items!r})").body[0]
                ast.increment_lineno(new, node.lineno - 1)
                body.append(new)
        else:
            body.append(node)
    tree.body = body
    ast.fix_missing_locations(tree)
    code = ast.unparse(tree) + "\n"
    # Reparse to associate actual output lines with their AL statement locations.
    rendered = ast.parse(code, filename)
    before = [n for n in ast.walk(tree) if isinstance(n, ast.stmt)]
    after = [n for n in ast.walk(rendered) if isinstance(n, ast.stmt)]
    locations = {p.lineno: a.lineno for p, a in zip(after, before, strict=True)}
    try:
        compile(code, filename, "exec", dont_inherit=True)
    except SyntaxError as exc:
        exc.lineno = locations.get(exc.lineno, exc.lineno)
        raise
    return code, locations
