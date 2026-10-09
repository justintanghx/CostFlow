"""Lightweight Excel-style formula evaluator for the 预算栏 (Phase 6.3).

We avoid pulling in the heavyweight ``formulas`` package because it has
extensive native dependencies that complicate distribution on Windows.
Instead, this module supports the small subset of Excel functions the
budget column actually needs:

* Arithmetic: ``+ - * / ()``
* References: ``=quantity*unit_price`` (column-key reference)
* Built-ins: ``SUM`` / ``IF`` / ``MAX`` / ``MIN`` / ``ROUND`` / ``ABS``

When a formula uses anything outside this safelist the evaluator raises
:class:`FormulaError`, which the UI catches and renders as ``#ERR`` in
the cell. Callers should keep formulas trivial — the budget row is the
only place this is used today.
"""

from __future__ import annotations

import ast
import math
import operator
from dataclasses import dataclass
from typing import Any


class FormulaError(Exception):
    """Raised when a formula references an unknown name or uses an
    unsupported operator/function."""


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.FloorDiv: operator.floordiv,
}

_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_CMP_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _builtin_sum(*args: Any) -> float:
    out = 0.0
    for a in args:
        if isinstance(a, (list, tuple)):
            out += float(sum(a))
        else:
            out += float(a or 0.0)
    return out


def _builtin_if(cond: Any, a: Any, b: Any) -> Any:
    return a if bool(cond) else b


def _builtin_round(value: Any, digits: Any = 0) -> float:
    return round(float(value or 0.0), int(digits))


def _builtin_abs(value: Any) -> float:
    return abs(float(value or 0.0))


_BUILTINS = {
    "SUM":   _builtin_sum,
    "IF":    _builtin_if,
    "MAX":   lambda *a: max(float(x or 0.0) for x in a),
    "MIN":   lambda *a: min(float(x or 0.0) for x in a),
    "ROUND": _builtin_round,
    "ABS":   _builtin_abs,
    "SQRT":  lambda x: math.sqrt(float(x or 0.0)),
}


@dataclass
class FormulaContext:
    """Variable bindings made available to expressions."""
    variables: dict[str, Any]


def is_formula(text: str) -> bool:
    return isinstance(text, str) and text.startswith("=")


def evaluate(expression: str, context: FormulaContext) -> Any:
    """Evaluate one formula. ``expression`` should start with ``=``.

    Returns the computed value; raises :class:`FormulaError` on any
    unsupported syntax.
    """
    if not expression:
        return None
    src = expression.lstrip("=").strip()
    if not src:
        return None
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as e:
        raise FormulaError(f"语法错误: {e.msg}") from e
    return _eval_node(tree.body, context)


def _eval_node(node: ast.AST, ctx: FormulaContext) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        name = node.id
        if name in ctx.variables:
            return ctx.variables[name]
        if name in _BUILTINS:
            return _BUILTINS[name]
        raise FormulaError(f"未知变量: {name}")
    if isinstance(node, ast.BinOp):
        op = _BIN_OPS.get(type(node.op))
        if not op:
            raise FormulaError(f"不支持的运算符: {type(node.op).__name__}")
        return op(
            float(_eval_node(node.left, ctx) or 0.0),
            float(_eval_node(node.right, ctx) or 0.0),
        )
    if isinstance(node, ast.UnaryOp):
        op = _UNARY_OPS.get(type(node.op))
        if not op:
            raise FormulaError(f"不支持的一元运算符: {type(node.op).__name__}")
        return op(float(_eval_node(node.operand, ctx) or 0.0))
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, ctx)
        for op_node, right_node in zip(node.ops, node.comparators, strict=False):
            op = _CMP_OPS.get(type(op_node))
            if not op:
                raise FormulaError(f"不支持的比较: {type(op_node).__name__}")
            right = _eval_node(right_node, ctx)
            if not op(left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Call):
        func = _eval_node(node.func, ctx)
        if not callable(func):
            raise FormulaError("不可调用对象")
        args = [_eval_node(a, ctx) for a in node.args]
        return func(*args)
    raise FormulaError(f"不支持的表达式节点: {type(node).__name__}")


def safe_eval(expression: str, variables: dict[str, Any]) -> Any:
    """Convenience wrapper: returns ``None`` on error instead of raising."""
    try:
        return evaluate(expression, FormulaContext(variables=variables))
    except FormulaError:
        return None
