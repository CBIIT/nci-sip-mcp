#!/usr/bin/env python3
"""Fail on tests that cannot catch a regression.

A test function (`test_*`) is rejected when it

- asserts nothing,
- asserts only how a mock was used (`assert_called*`, `call_count`, ...), or
- asserts only that something is callable.

A test module is rejected when its docstring states a coverage aim ("improve
coverage", "coverage to 95%", "95% coverage"): a test exists for the behaviour
it protects, not for a number.

A test or support module is rejected when a directly selected socket port is
returned from its owning context or used after context exit or explicit close.
A returned endpoint is checked through unpacking, binary operators, `str()`,
`format()`, and a string literal's `.format()` or `.join()`. Other calls count as computed
while owned. This checks direct `socket` constructors and `getsockname()[1]`,
not aliases, branch-sensitive dataflow, or embedded child code.
Only call-free `assert` comparisons are exempt after release, and tracked bindings
are cleared only by single-name assignments, annotated assignments or `with` targets.

An assertion is an `assert` statement, a `unittest` assertion method
(`self.assertEqual`, `self.assertRaises`, `self.fail`, ...), `pytest.raises`, or a
call to a helper whose name starts with `assert_` and is not a mock assertion. An
assertion inside a function or a class that the test defines and then never uses
does not count: it never runs. A definition counts as used when the test reads its
name or it carries a decorator.

    python scripts/validation/check_test_quality.py tests/test_a.py [...]
"""

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

TestFunction = ast.FunctionDef | ast.AsyncFunctionDef
Definition = TestFunction | ast.ClassDef

COVERAGE_AIM = re.compile(
    r"\b(improv|increas|rais|boost)\w*\s+(the\s+)?(\w+\s+)?coverage\b"
    r"|coverage\s+to\s+\d+\s*%|\d+\s*%\s+coverage\b",
    re.IGNORECASE,
)
# `assert`, a unittest method such as assertEqual or fail, pytest.raises, or a helper such
# as assert_valid.
ASSERTION = re.compile(r"assert|assert[A-Z]\w*|fail|raises|_?assert_\w+")
MOCK_ASSERTION = re.compile(
    r"assert_(not_)?(called|awaited)\w*|assert_any_(call|await)|assert_has_(calls|awaits)"
)
WEAK = {"mock": "how a mock was used", "callable": "that something is callable"}
MOCK_STATE = {
    "called",
    "call_count",
    "call_args",
    "call_args_list",
    "mock_calls",
    "method_calls",
    "await_count",
    "await_args",
    "await_args_list",
}


def _called_name(call: ast.Call) -> str:
    function = call.func
    if isinstance(function, ast.Attribute):
        return function.attr
    return function.id if isinstance(function, ast.Name) else ""


def _reads_mock_state(node: ast.AST) -> bool:
    return any(
        isinstance(child, ast.Attribute) and child.attr in MOCK_STATE for child in ast.walk(node)
    )


def _is_callable_check(node: ast.AST) -> bool:
    return any(
        isinstance(child, ast.Call) and _called_name(child) == "callable"
        for child in ast.walk(node)
    )


def _kind(node: ast.AST) -> str | None:
    """Classify a node as a `mock`, `callable` or `behaviour` assertion, or None."""

    if isinstance(node, ast.Assert):
        subject, name = node.test, "assert"
    elif isinstance(node, ast.Call):
        subject, name = node, _called_name(node)
    else:
        return None
    if MOCK_ASSERTION.fullmatch(name):
        return "mock"
    if not ASSERTION.fullmatch(name):
        return None
    if _reads_mock_state(subject):
        return "mock"
    return "callable" if _is_callable_check(subject) else "behaviour"


def _names_read(test: TestFunction) -> set[str]:
    return {
        node.id
        for node in ast.walk(test)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }


def _nodes_that_run(test: TestFunction) -> Iterator[ast.AST]:
    """The nodes of a test, without the functions and classes it defines and never uses."""

    read = _names_read(test)
    pending = list(ast.iter_child_nodes(test))
    while pending:
        node = pending.pop()
        if isinstance(node, Definition) and not node.decorator_list and node.name not in read:
            continue
        if isinstance(node, ast.ClassDef):
            # The methods of a class in use are called through its instances.
            yield from ast.walk(node)
        else:
            yield node
            pending.extend(ast.iter_child_nodes(node))


def _finding(test: TestFunction) -> str | None:
    kinds = {kind for node in _nodes_that_run(test) if (kind := _kind(node))}
    if "behaviour" in kinds:
        return None
    if not kinds:
        return "asserts nothing"
    weak = " and ".join(WEAK[kind] for kind in sorted(kinds))
    return f"only asserts {weak}; assert the result or the effect as well"


def _named_call(node: ast.AST, receiver: str | None, method: str) -> bool:
    match node:
        case ast.Call(func=ast.Attribute(value=ast.Name(id=target), attr=name)):
            return (target, name) == (receiver, method)
        case _:
            return False


def _socket(node: ast.expr) -> bool:
    return _named_call(node, "socket", "socket") or _named_call(node, "socket", "create_server")


def _port_read(node: ast.AST, socket: str | None) -> bool:
    match node:
        case ast.Subscript(value=address, slice=ast.Constant(value=1)):
            return _named_call(address, socket, "getsockname")
        case _:
            return False


def _assignment(statement: ast.stmt) -> tuple[str, ast.expr] | None:
    match statement:
        case ast.Assign(targets=[ast.Name(id=name)], value=value):
            return name, value
        case ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value):
            return name, value
        case _:
            return None


def _remember_port(statement: ast.stmt, socket: str | None, ports: set[str]) -> str | None:
    if binding := _assignment(statement):
        name, value = binding
        ports.discard(name)
        if _port_read(value, socket):
            ports.add(name)
        if name == socket:
            return None
    return socket


def _local_nodes(node: ast.AST) -> Iterator[ast.AST]:
    if isinstance(node, Definition | ast.Lambda):
        return  # Nested definitions are checked in their own statement lists.
    if _receipt_comparison(node):
        return  # Comparing a recorded port is not a new use of the endpoint.
    yield node
    for child in ast.iter_child_nodes(node):
        yield from _local_nodes(child)


def _receipt_comparison(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Assert)
        and isinstance(node.test, ast.Compare)
        and not any(isinstance(child, ast.Call) for child in ast.walk(node))
    )


def _is_port(node: ast.expr, socket: str | None, ports: set[str]) -> bool:
    return _port_read(node, socket) or (
        isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in ports
    )


def _port_use(node: ast.AST, socket: str | None, ports: set[str]) -> ast.expr | None:
    return next(
        (
            child
            for child in _local_nodes(node)
            if isinstance(child, ast.expr) and _is_port(child, socket, ports)
        ),
        None,
    )


def _formats_value(call: ast.Call) -> bool:
    match call.func:
        case ast.Name(id="str" | "format"):
            return True
        case ast.Attribute(value=ast.Constant(value=str()), attr="format" | "join"):
            return True
        case _:
            return False


def _returned_parts(value: ast.expr) -> Iterator[ast.expr]:
    match value:
        case ast.FormattedValue(value=part) | ast.Starred(value=part):
            yield part
        case ast.Call(args=args, keywords=keywords) if _formats_value(value):
            yield from args
            yield from (keyword.value for keyword in keywords)
        case ast.BinOp() | ast.Tuple() | ast.List() | ast.Set() | ast.Dict() | ast.JoinedStr():
            yield from (
                child for child in ast.iter_child_nodes(value) if isinstance(child, ast.expr)
            )


def _returned_port(value: ast.expr, socket: str | None, ports: set[str]) -> bool:
    return _is_port(value, socket, ports) or any(
        _returned_port(part, socket, ports) for part in _returned_parts(value)
    )


def _return_escape(statement: ast.stmt, socket: str | None, ports: set[str]) -> int | None:
    for node in _local_nodes(statement):
        # A returned endpoint outlives __exit__; a yield leaves the context open.
        if (
            isinstance(node, ast.Return)
            and node.value is not None
            and _returned_port(node.value, socket, ports)
        ):
            return node.lineno
    return None


def _bound_names(target: ast.expr) -> Iterator[ast.Name]:
    match target:
        case ast.Name(ctx=ast.Store()) as name:
            yield name
        case ast.Tuple(elts=items) | ast.List(elts=items):
            for item in items:
                yield from _bound_names(item)
        case ast.Starred(value=item):
            yield from _bound_names(item)


def _after_context(statements: list[ast.stmt]) -> Iterator[ast.stmt | ast.expr]:
    for statement in statements:
        if not isinstance(statement, ast.With | ast.AsyncWith):
            yield statement
            continue
        # The next context evaluates each manager before binding its target and entering its body.
        for item in statement.items:
            yield item.context_expr
            if item.optional_vars is not None:
                yield from _bound_names(item.optional_vars)
        yield from _after_context(statement.body)


def _used_after_release(
    statements: list[ast.stmt], socket: str | None, ports: set[str]
) -> int | None:
    for step in _after_context(statements):
        if use := _port_use(step, socket, ports):
            return use.lineno
        if isinstance(step, ast.stmt):
            socket = _remember_port(step, socket, ports)
        elif isinstance(step, ast.Name) and isinstance(step.ctx, ast.Store):
            ports.discard(step.id)
            if step.id == socket:
                socket = None
    return None


def _escape_line(
    owned: list[ast.stmt], after: list[ast.stmt], socket: str | None, *, context: bool
) -> int | None:
    ports: set[str] = set()
    for index, statement in enumerate(owned):
        if isinstance(statement, ast.Expr) and _named_call(statement.value, socket, "close"):
            return _used_after_release(owned[index + 1 :] + after, socket, ports)
        socket = _remember_port(statement, socket, ports)
        if context and (line := _return_escape(statement, socket, ports)) is not None:
            return line
    return _used_after_release(after, socket, ports)


def _context_escapes(statement: ast.With, after: list[ast.stmt]) -> Iterator[int]:
    for item in statement.items:
        if isinstance(item.optional_vars, ast.Name) and _socket(item.context_expr):
            line = _escape_line(statement.body, after, item.optional_vars.id, context=True)
            if line is not None:
                yield line


def _socket_escapes(statements: list[ast.stmt]) -> Iterator[int]:
    for index, statement in enumerate(statements):
        if isinstance(statement, ast.With):
            yield from _context_escapes(statement, statements[index + 1 :])
        elif (
            (binding := _assignment(statement))
            and _socket(binding[1])
            and (line := _escape_line(statements[index + 1 :], [], binding[0], context=False))
            is not None
        ):
            yield line


def _statement_lists(tree: ast.Module) -> Iterator[list[ast.stmt]]:
    """Check direct bindings in each suite, without following flow between suites."""

    for node in ast.walk(tree):
        for _, field in ast.iter_fields(node):
            if isinstance(field, list):
                suite = [item for item in field if isinstance(item, ast.stmt)]
                if suite:
                    yield suite


def _assertion_findings(tree: ast.Module, path: Path) -> Iterator[str]:
    if COVERAGE_AIM.search(ast.get_docstring(tree) or ""):
        yield f"{path}:1: the module docstring states a coverage aim"
    for node in ast.walk(tree):
        if isinstance(node, TestFunction) and node.name.startswith("test_"):
            problem = _finding(node)
            if problem:
                yield f"{path}:{node.lineno}: {node.name} {problem}"


def findings(path: Path) -> list[str]:
    """The findings of one test or support file, each as `path:line: message`."""

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = list(_assertion_findings(tree, path))
    lines = {line for suite in _statement_lists(tree) for line in _socket_escapes(suite)}
    found.extend(
        f"{path}:{line}: selected port escapes its socket; keep the listener owned"
        for line in sorted(lines)
    )
    return found


def main(arguments: list[str]) -> int:
    found = [line for argument in arguments for line in findings(Path(argument))]
    if not found:
        return 0
    print("Tests that cannot catch a regression:")
    print("\n".join(found))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
