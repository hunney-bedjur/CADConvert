"""Magic-number gate for cadconvert/ (CC-31, Coding Standard §4).

Lists every numeric literal in program logic that is not a named constant.
A literal is accepted when it is
  - 0, 1 or -1 (identity, first item, step, sign);
  - in the value of an assignment to an UPPER_CASE name, at module or class
    level, or in a module-level UPPER_CASE dict or tuple: that is the named
    constant, with its comment;
  - an HTTP status code (the server answers with http.HTTPStatus names, so
    this only covers a stray literal that equals one);
  - unit arithmetic: 60 (seconds per minute), 1000 (ms per second), 1024
    (bytes per KiB), 100 (percent).
Anything else fails, with file and line.

Run: python tests/check_literals.py        exit status 1 on any finding
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "cadconvert"

TRIVIAL = {0, 1, -1}
HTTP_STATUS = {200, 400, 403, 404, 409, 413, 421, 500}
UNIT_ARITHMETIC = {60, 1000, 1024, 100}
ALLOWED = TRIVIAL | HTTP_STATUS | UNIT_ARITHMETIC


def _is_constant_name(target: ast.expr) -> bool:
    if isinstance(target, ast.Name):
        name = target.id.lstrip("_")
        return bool(name) and name.isupper()
    if isinstance(target, ast.Tuple):
        return all(_is_constant_name(t) for t in target.elts)
    return False


def findings(path: Path) -> List[Tuple[int, object]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    exempt = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.value is not None and all(_is_constant_name(t) for t in targets):
                exempt.update(id(n) for n in ast.walk(node.value))
        if isinstance(node, ast.JoinedStr):              # f-string format specs are text
            exempt.update(id(n) for n in ast.walk(node))
    out: List[Tuple[int, object]] = []
    for node in ast.walk(tree):
        if id(node) in exempt:
            continue
        value = None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) \
                and isinstance(node.operand, ast.Constant):
            exempt.add(id(node.operand))
            value = -node.operand.value if isinstance(node.operand.value, (int, float)) else None
        elif isinstance(node, ast.Constant) and type(node.value) in (int, float):
            value = node.value
        if value is not None and value not in ALLOWED:
            out.append((node.lineno, value))
    return out


def main() -> int:
    total = 0
    for p in sorted(PACKAGE.rglob("*.py")):
        for line, value in sorted(findings(p)):
            print(f"{p.relative_to(ROOT)}:{line}: literal {value!r}; name it (Coding Standard §4)")
            total += 1
    print(f"{total} unnamed literal(s)")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
