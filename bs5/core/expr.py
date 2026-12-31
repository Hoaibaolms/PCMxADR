"""Boolean/arithmetic expression evaluator compatible with BlueStacks ImapExpr conditions and XExpr/YExpr."""

from __future__ import annotations

import re
from typing import Dict


_TOKEN_RE = re.compile(
    r"\s*(>=|<=|==|!=|&&|\|\||[&|!()+\-*/^<>]|(?:\d+(?:\.\d+)?)|(?:[A-Za-z_][A-Za-z0-9_]*))"
)


def eval_expr(expr: str, env: Dict[str, float | bool]) -> float:
    """Evaluate a BlueStacks keymapper condition or coordinate expression.

    Empty strings return 1.0 for convenience only if explicitly handled by caller;
    here empty returns 0.0 so callers decide default semantics.
    Supports: ||, &&, |, &, !, (), +, -, *, /, ==, !=, <, <=, >, >=, and numeric/bool tags.
    """
    text = (expr or "").strip()
    if not text:
        return 0.0
    tokens = _TOKEN_RE.findall(text)
    if not tokens:
        return 0.0
    pos = 0

    def peek() -> str:
        return tokens[pos] if pos < len(tokens) else ""

    def consume() -> str:
        nonlocal pos
        tok = tokens[pos]
        pos += 1
        return tok

    def parse_or() -> float:
        val = parse_and()
        while peek() in ("||", "|"):
            consume()
            rhs = parse_and()
            val = 1.0 if (bool(val) or bool(rhs)) else 0.0
        return val

    def parse_and() -> float:
        val = parse_cmp()
        while peek() in ("&&", "&"):
            consume()
            rhs = parse_cmp()
            val = 1.0 if (bool(val) and bool(rhs)) else 0.0
        return val

    def parse_cmp() -> float:
        val = parse_add()
        while peek() in ("==", "!=", "<", "<=", ">", ">="):
            op = consume()
            rhs = parse_add()
            if op == "==":
                val = 1.0 if val == rhs else 0.0
            elif op == "!=":
                val = 1.0 if val != rhs else 0.0
            elif op == "<":
                val = 1.0 if val < rhs else 0.0
            elif op == "<=":
                val = 1.0 if val <= rhs else 0.0
            elif op == ">":
                val = 1.0 if val > rhs else 0.0
            elif op == ">=":
                val = 1.0 if val >= rhs else 0.0
        return val

    def parse_add() -> float:
        val = parse_mul()
        while peek() in ("+", "-"):
            op = consume()
            rhs = parse_mul()
            val = val + rhs if op == "+" else val - rhs
        return val

    def parse_mul() -> float:
        val = parse_unary()
        while peek() in ("*", "/"):
            op = consume()
            rhs = parse_unary()
            val = val * rhs if op == "*" else (val / rhs if rhs != 0.0 else 0.0)
        return val

    def parse_unary() -> float:
        if peek() == "!":
            consume()
            return 0.0 if bool(parse_unary()) else 1.0
        if peek() == "-":
            consume()
            return -parse_unary()
        if peek() == "+":
            consume()
            return parse_unary()
        return parse_primary()

    def parse_primary() -> float:
        tok = peek()
        if not tok:
            return 0.0
        if tok == "(":
            consume()
            val = parse_or()
            if peek() == ")":
                consume()
            return val
        consume()
        if tok.lower() == "true":
            return 1.0
        if tok.lower() == "false":
            return 0.0
        try:
            return float(tok)
        except ValueError:
            v = env.get(tok, 0.0)
            return float(v) if isinstance(v, (int, float)) else (1.0 if v else 0.0)

    return parse_or()


def eval_condition(expr: str, env: Dict[str, float | bool], *, empty_default: bool = True) -> bool:
    if not (expr or "").strip():
        return empty_default
    return bool(eval_expr(expr, env))
