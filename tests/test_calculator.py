import pytest

from app.tools.calculator import calculator


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("(5 - 3) / 3 * 100", "66.666666666667"),
        ("-2 * (3 + 4)", "-14"),
        ("1 / 8", "0.125"),
        ("100", "100"),
        (".5 + .25", "0.75"),
    ],
)
def test_calculator_evaluates_arithmetic(
    expression: str,
    expected: str,
) -> None:
    result = calculator({"expression": expression})

    assert result.outcome == "ok"
    assert result.data == {
        "expression": expression,
        "value": expected,
        "scale": 12,
    }


@pytest.mark.parametrize(
    ("expression", "reason"),
    [
        ("__import__('os').system('dir')", "missing_number"),
        ("2 ** 3", "missing_number"),
        ("1e3", "unexpected_token"),
        ("1 / 0", "division_by_zero"),
        ("()", "missing_number"),
        ("(1 + 2", "missing_closing_parenthesis"),
    ],
)
def test_calculator_rejects_unsafe_or_invalid_expressions(
    expression: str,
    reason: str,
) -> None:
    result = calculator({"expression": expression})

    assert result.outcome == "error"
    assert result.data["error"]["code"] == "calculator_invalid_expression"
    assert result.data["error"]["details"]["reason"] == reason
