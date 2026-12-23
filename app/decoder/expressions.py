"""Safe arithmetic expressions over signals (Derived sheet, math channels).

``compile_expression("[CellVoltage] * [CellCurrent]")`` parses the text once
and accepts only what a formula needs: numbers, ``[signal name]``
references, ``+ - * / ** %``, unary minus, parentheses and a short list of
functions (``abs min max sqrt exp log log10 sin cos tan``). No names,
attributes, subscripts or other calls exist in the language, so an
expression cannot reach Python itself (the old math-channel ``eval`` with
numpy in its namespace could, through attribute access).

The same compiled expression evaluates scalars (live decoding) and numpy
arrays (Analysis Suite): operators are generic and the functions are numpy
ufuncs.
"""

from __future__ import annotations

import ast
import operator
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional

import numpy as np

_REF = re.compile(r"\[([^\[\]]+)\]")


def _power(base: Any, exponent: Any) -> Any:
    # Always in floating point: exact integer powers such as 9**9**9 would
    # occupy the reader thread for minutes. Overflow gives inf, like "/ 0".
    return np.power(np.asarray(base, dtype=float), exponent)[()]


_BINOPS: Dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: _power, ast.Mod: operator.mod,
}
_CMPOPS: Dict[type, Callable[[Any, Any], Any]] = {
    ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.Eq: operator.eq, ast.NotEq: operator.ne,
}
_UNARY: Dict[type, Callable[[Any], Any]] = {ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS: Dict[str, Callable[..., Any]] = {
    "abs": np.abs, "sqrt": np.sqrt, "exp": np.exp, "log": np.log, "log10": np.log10,
    "sin": np.sin, "cos": np.cos, "tan": np.tan,
    "min": lambda *a: np.minimum.reduce(np.broadcast_arrays(*a)) if len(a) > 1 else a[0],
    "max": lambda *a: np.maximum.reduce(np.broadcast_arrays(*a)) if len(a) > 1 else a[0],
}
_SAFE_NP_FUNCS: Dict[str, Callable[..., Any]] = {
    "abs": np.abs, "sqrt": np.sqrt, "exp": np.exp, "log": np.log, "log10": np.log10, "log2": np.log2,
    "sin": np.sin, "cos": np.cos, "tan": np.tan,
    "arcsin": np.arcsin, "arccos": np.arccos, "arctan": np.arctan, "arctan2": np.arctan2,
    "sinh": np.sinh, "cosh": np.cosh, "tanh": np.tanh,
    "minimum": np.minimum, "maximum": np.maximum, "min": np.min, "max": np.max, "clip": np.clip,
    "mean": np.mean, "std": np.std, "median": np.median, "sum": np.sum, "cumsum": np.cumsum,
    "diff": np.diff, "gradient": np.gradient, "round": np.round, "floor": np.floor, "ceil": np.ceil,
    "sign": np.sign, "power": np.power, "square": np.square, "where": np.where,
    "isnan": np.isnan, "isfinite": np.isfinite, "isinf": np.isinf, "nan_to_num": np.nan_to_num,
    "deg2rad": np.deg2rad, "rad2deg": np.rad2deg,
}
_SAFE_CONSTS: Dict[str, float] = {"pi": float(np.pi), "e": float(np.e)}


class ExpressionError(ValueError):
    """The expression is not a valid formula (message says what is wrong)."""


@dataclass(frozen=True)
class Expression:
    text: str
    refs: List[str] = field(default_factory=list)      # signal names, in order of first use
    _tree: Any = None
    _funcs: Mapping[str, Callable[..., Any]] = field(default_factory=lambda: _FUNCS)
    _allow_math_extras: bool = False

    def evaluate(self, values: Mapping[str, Any]) -> Any:
        """Evaluate with ``values[name]`` for every reference (scalars or
        numpy arrays). Division by zero gives inf / nan, never an exception."""
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            return _eval(self._tree, values, self.refs, self._funcs, self._allow_math_extras)


def compile_expression(text: str) -> Expression:
    return _compile(text, _FUNCS, allow_math_extras=False)


def compile_math_expression(
    text: str, extra_funcs: Optional[Mapping[str, Callable[..., Any]]] = None
) -> Expression:
    """Compile an Analysis Suite math-channel expression without ``eval()``.

    Accepts the same safe arithmetic grammar as ``compile_expression`` plus
    caller-provided time-axis functions (``diff``, ``integral``, …),
    allow-listed ``np.<ufunc>(...)`` calls, ``pi``/``e`` constants, and
    elementwise comparisons (for ``np.where(...)``). Arbitrary names,
    attributes, subscripts and builtins remain rejected at parse time.
    """
    funcs = dict(_FUNCS)
    if extra_funcs:
        funcs.update(extra_funcs)
    return _compile(text, funcs, allow_math_extras=True)


def _compile(
    text: str, funcs: Mapping[str, Callable[..., Any]], *, allow_math_extras: bool
) -> Expression:
    refs: List[str] = []

    def placeholder(m: "re.Match[str]") -> str:
        name = m.group(1).strip()
        if not name:
            raise ExpressionError("empty [ ] reference")
        if name not in refs:
            refs.append(name)
        return f"__ref{refs.index(name)}"

    if "__ref" in str(text or ""):
        raise ExpressionError("'__ref' is reserved — write signals as [Signal Name]")
    source = _REF.sub(placeholder, str(text or "")).strip()
    if not source:
        raise ExpressionError("the expression is empty")
    if "[" in source or "]" in source:
        raise ExpressionError("unbalanced [ ] in the expression")
    try:
        tree = ast.parse(source, mode="eval").body
    except SyntaxError as exc:
        raise ExpressionError(f"not a valid formula ({exc.msg})") from None
    _check(tree, len(refs), funcs, allow_math_extras)
    return Expression(str(text), refs, tree, funcs, allow_math_extras)


def _check(
    node: ast.AST,
    n_refs: int,
    funcs: Mapping[str, Callable[..., Any]],
    allow_math_extras: bool,
) -> None:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ExpressionError(f"only numbers are allowed as constants, not {node.value!r}")
    elif isinstance(node, ast.Name):
        m = re.fullmatch(r"__ref(\d+)", node.id)
        if m is not None and int(m.group(1)) < n_refs:
            return
        if allow_math_extras and node.id in _SAFE_CONSTS:
            return
        raise ExpressionError(f"unknown name {node.id!r} — write signals as [Signal Name]")
    elif isinstance(node, ast.Attribute) and allow_math_extras:
        if (
            isinstance(node.value, ast.Name)
            and node.value.id == "np"
            and node.attr in _SAFE_CONSTS
        ):
            return
        raise ExpressionError(f"attribute access {node.attr!r} is not allowed")
    elif isinstance(node, ast.BinOp):
        if type(node.op) not in _BINOPS:
            raise ExpressionError("only + - * / ** % are allowed")
        _check(node.left, n_refs, funcs, allow_math_extras)
        _check(node.right, n_refs, funcs, allow_math_extras)
    elif isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UNARY:
            raise ExpressionError("only unary - and + are allowed")
        _check(node.operand, n_refs, funcs, allow_math_extras)
    elif isinstance(node, ast.Compare) and allow_math_extras:
        if len(node.ops) != 1 or type(node.ops[0]) not in _CMPOPS:
            raise ExpressionError("only single comparisons (<, <=, >, >=, ==, !=) are allowed")
        _check(node.left, n_refs, funcs, allow_math_extras)
        _check(node.comparators[0], n_refs, funcs, allow_math_extras)
    elif isinstance(node, ast.Call):
        if node.keywords:
            raise ExpressionError("keyword arguments are not allowed in formulas")
        if isinstance(node.func, ast.Name) and node.func.id in funcs:
            fn_name = node.func.id
        elif (
            allow_math_extras
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "np"
            and node.func.attr in _SAFE_NP_FUNCS
        ):
            fn_name = f"np.{node.func.attr}"
        else:
            raise ExpressionError(f"allowed functions: {', '.join(sorted(funcs))}")
        if not node.args:
            raise ExpressionError(f"{fn_name}() needs an argument")
        for arg in node.args:
            _check(arg, n_refs, funcs, allow_math_extras)
    else:
        raise ExpressionError(f"{type(node).__name__} is not allowed in a formula")


def _eval(
    node: ast.AST,
    values: Mapping[str, Any],
    refs: List[str],
    funcs: Mapping[str, Callable[..., Any]],
    allow_math_extras: bool,
) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if allow_math_extras and node.id in _SAFE_CONSTS:
            return _SAFE_CONSTS[node.id]
        return values[refs[int(node.id[5:])]]
    if isinstance(node, ast.Attribute) and allow_math_extras:
        return _SAFE_CONSTS[node.attr]
    if isinstance(node, ast.BinOp):
        left = _eval(node.left, values, refs, funcs, allow_math_extras)
        right = _eval(node.right, values, refs, funcs, allow_math_extras)
        if isinstance(node.op, ast.Div) and np.isscalar(right) and right == 0:
            return float("nan") if np.isscalar(left) and left == 0 else float("inf") * np.sign(left)
        return _BINOPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp):
        return _UNARY[type(node.op)](_eval(node.operand, values, refs, funcs, allow_math_extras))
    if isinstance(node, ast.Compare) and allow_math_extras:
        left = _eval(node.left, values, refs, funcs, allow_math_extras)
        right = _eval(node.comparators[0], values, refs, funcs, allow_math_extras)
        return _CMPOPS[type(node.ops[0])](left, right)
    if isinstance(node, ast.Call):
        args = [_eval(a, values, refs, funcs, allow_math_extras) for a in node.args]
        if isinstance(node.func, ast.Name):
            return funcs[node.func.id](*args)
        if allow_math_extras and isinstance(node.func, ast.Attribute):
            return _SAFE_NP_FUNCS[node.func.attr](*args)
    raise ExpressionError(f"{type(node).__name__} is not allowed")  # pragma: no cover - rejected at compile
