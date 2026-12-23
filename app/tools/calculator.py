"""Restricted decimal calculator with no general expression evaluation."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import (
    Decimal,
    DecimalException,
    ROUND_HALF_UP,
    localcontext,
)
from typing import Any

from pydantic import ValidationError

from app.models import CalculatorArguments, ToolResult


DEFAULT_SCALE = 12


class _ExpressionError(ValueError):
    """A controlled parser failure that maps to a tool error."""


class _ExpressionParser:
    def __init__(self, expression: str) -> None:
        self.expression = expression
        self.index = 0

    def parse(self) -> Decimal:
        value = self._parse_expression()
        self._skip_whitespace()
        if not self._at_end():
            raise _ExpressionError("unexpected_token")
        return value

    def _parse_expression(self) -> Decimal:
        value = self._parse_term()
        while True:
            operator = self._peek_operator()
            if operator not in {"+", "-"}:
                return value
            self.index += 1
            right = self._parse_term()
            if operator == "+":
                value += right
            else:
                value -= right

    def _parse_term(self) -> Decimal:
        value = self._parse_unary()
        while True:
            operator = self._peek_operator()
            if operator not in {"*", "/"}:
                return value
            self.index += 1
            right = self._parse_unary()
            if operator == "*":
                value *= right
            else:
                if right.is_zero():
                    raise _ExpressionError("division_by_zero")
                value /= right

    def _parse_unary(self) -> Decimal:
        operator = self._peek_operator()
        if operator not in {"+", "-"}:
            return self._parse_primary()
        self.index += 1
        value = self._parse_unary()
        return value if operator == "+" else -value

    def _parse_primary(self) -> Decimal:
        self._skip_whitespace()
        if self._peek() == "(":
            self.index += 1
            value = self._parse_expression()
            self._skip_whitespace()
            if self._peek() != ")":
                raise _ExpressionError("missing_closing_parenthesis")
            self.index += 1
            return value
        return self._parse_number()

    def _parse_number(self) -> Decimal:
        self._skip_whitespace()
        start = self.index
        saw_digit = False

        while self._peek().isdigit():
            saw_digit = True
            self.index += 1

        if self._peek() == ".":
            self.index += 1
            while self._peek().isdigit():
                saw_digit = True
                self.index += 1

        if not saw_digit:
            raise _ExpressionError("missing_number")

        try:
            return Decimal(self.expression[start : self.index])
        except DecimalException as exc:
            raise _ExpressionError("invalid_number") from exc

    def _peek_operator(self) -> str | None:
        self._skip_whitespace()
        return self._peek()

    def _peek(self) -> str:
        if self._at_end():
            return ""
        return self.expression[self.index]

    def _at_end(self) -> bool:
        return self.index >= len(self.expression)

    def _skip_whitespace(self) -> None:
        while not self._at_end() and self.expression[self.index].isspace():
            self.index += 1


def _error_result(
    message: str,
    *,
    code: str,
    reason: str,
) -> ToolResult:
    return ToolResult(
        outcome="error",
        summary=message,
        data={
            "error": {
                "code": code,
                "message": message,
                "retryable": False,
                "details": {"reason": reason},
            }
        },
    )


def calculator(
    arguments: CalculatorArguments | Mapping[str, Any],
    *,
    scale: int = DEFAULT_SCALE,
) -> ToolResult:
    """Evaluate one arithmetic expression using decimal-safe operations."""

    try:
        request = CalculatorArguments.model_validate(arguments)
    except ValidationError:
        return _error_result(
            "calculator 参数不合法。",
            code="tool_rejected",
            reason="arguments_invalid",
        )

    if not 0 <= scale <= DEFAULT_SCALE:
        return _error_result(
            "calculator 精度配置不合法。",
            code="calculator_invalid_expression",
            reason="scale_invalid",
        )

    try:
        with localcontext() as context:
            context.prec = max(64, len(request.expression) + 32)
            context.rounding = ROUND_HALF_UP
            value = _ExpressionParser(request.expression).parse()
            quantum = Decimal(1).scaleb(-scale)
            rounded = value.quantize(quantum, rounding=ROUND_HALF_UP)
    except _ExpressionError as exc:
        return _error_result(
            "calculator 表达式不合法。",
            code="calculator_invalid_expression",
            reason=str(exc),
        )
    except (DecimalException, OverflowError, ValueError):
        return _error_result(
            "calculator 无法计算该表达式。",
            code="calculator_invalid_expression",
            reason="calculation_failed",
        )

    if rounded.is_zero():
        rounded = abs(rounded)
    normalized = format(rounded, "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")

    return ToolResult(
        outcome="ok",
        summary=f"计算结果为 {normalized}。",
        data={
            "expression": request.expression,
            "value": normalized,
            "scale": scale,
        },
    )
