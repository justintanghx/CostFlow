import unittest

import pytest

from costflow.services.formula_engine import (
    FormulaContext,
    FormulaError,
    evaluate,
    is_formula,
    safe_eval,
)

pytestmark = pytest.mark.unit


class FormulaEngineTest(unittest.TestCase):
    def test_is_formula_requires_leading_equal_sign(self):
        self.assertTrue(is_formula("=quantity*unit_price"))
        self.assertFalse(is_formula("quantity*unit_price"))
        self.assertFalse(is_formula(None))

    def test_evaluate_arithmetic_references_and_builtins(self):
        ctx = FormulaContext({"quantity": 3, "unit_price": 12.5, "pending": 4})

        self.assertEqual(evaluate("=quantity*unit_price + pending", ctx), 41.5)
        self.assertEqual(evaluate("=SUM(quantity, pending, 1)", ctx), 8.0)
        self.assertEqual(evaluate("=IF(quantity > 2, ROUND(unit_price, 0), 0)", ctx), 12)

    def test_evaluate_rejects_unknown_variable_and_unsupported_syntax(self):
        with self.assertRaises(FormulaError):
            evaluate("=missing + 1", FormulaContext({}))
        with self.assertRaises(FormulaError):
            evaluate("=[1, 2, 3]", FormulaContext({}))

    def test_safe_eval_returns_none_on_formula_error(self):
        self.assertIsNone(safe_eval("=missing + 1", {}))
        self.assertEqual(safe_eval("=ABS(-5)", {}), 5.0)

    def test_syntax_error_keeps_parser_cause_and_public_error_contract(self):
        with self.assertRaises(FormulaError) as caught:
            evaluate("=SUM(", FormulaContext({}))
        error = caught.exception
        self.assertIsInstance(error.__cause__, SyntaxError)
        self.assertEqual(str(error), f"语法错误: {error.__cause__.msg}")
        self.assertIsNone(safe_eval("=SUM(", {}))


if __name__ == "__main__":
    unittest.main()
