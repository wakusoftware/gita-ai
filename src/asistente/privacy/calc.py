"""Herramienta `calcular` (11.2): aritmética local sobre montos ocultos.

El modelo escribe la operación con fichas (`MONTO_2 + MONTO_5`, `MONTO_1 > MONTO_3`,
`MONTO_4 * 0.15`). El middleware restaura los valores reales antes de ejecutar, así que aquí
llegan montos reales: se calculan localmente y el resultado vuelve a ocultarse al ir al modelo.
"""

import ast
import operator
import re
from decimal import Decimal, InvalidOperation

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from asistente.privacy.engine import CURRENCY, REGEX_RULES

MONEY_RE = dict(REGEX_RULES)["MONTO"]
CURRENCY_RE = re.compile(CURRENCY, re.I)
SCALES = {
    "mm": 10**6,
    "millones": 10**6,
    "millón": 10**6,
    "mil millones": 10**9,
    "m": 10**6,
    "k": 10**3,
    "mil": 10**3,
}
OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.USub: operator.neg,
    ast.Gt: operator.gt,
    ast.Lt: operator.lt,
    ast.GtE: operator.ge,
    ast.LtE: operator.le,
    ast.Eq: operator.eq,
}


class CalcError(ValueError):
    pass


def _currency(text: str) -> str:
    m = CURRENCY_RE.search(text)
    if not m:
        return ""
    c = m.group(0).upper().replace(".", "")
    return {"US$": "USD", "$": "USD", "€": "EUR", "BS": "Bs.", "BSS": "Bs.", "VES": "Bs."}.get(c, c)


def parse_amount(text: str) -> tuple[Decimal, str]:
    """'Bs. 1.234.567,89' → (1234567.89, 'Bs.'); 'USD 450,000' → (450000, 'USD')."""
    currency = _currency(text)
    scale = 1
    low = text.lower()
    for word, factor in sorted(SCALES.items(), key=lambda s: -len(s[0])):
        if re.search(rf"\d\s?{re.escape(word)}\b", low):
            scale = factor
            break
    num = re.search(r"\d[\d.,\s]*", text)
    if not num:
        raise CalcError(f"No encontré un número en '{text}'.")
    digits = num.group(0).strip().replace(" ", "")
    if "," in digits and "." in digits:
        decimal_sep = "," if digits.rfind(",") > digits.rfind(".") else "."
    elif "," in digits:
        decimal_sep = "," if len(digits.rsplit(",", 1)[1]) != 3 else ""
    elif "." in digits:
        decimal_sep = "." if len(digits.rsplit(".", 1)[1]) != 3 else ""
    else:
        decimal_sep = ""
    thousands = {",", "."} - {decimal_sep}
    for sep in thousands:
        digits = digits.replace(sep, "")
    if decimal_sep:
        digits = digits.replace(decimal_sep, ".")
    try:
        return Decimal(digits) * scale, currency
    except InvalidOperation as exc:
        raise CalcError(f"No pude interpretar '{text}'.") from exc


def format_amount(value: Decimal, currency: str) -> str:
    q = value.quantize(Decimal("0.01"))
    if currency == "Bs.":
        body = f"{q:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"Bs. {body}"
    return f"{currency} {q:,.2f}".strip()


def evaluate(expression: str) -> str:
    amounts: list[tuple[Decimal, str]] = []

    def take(m: re.Match) -> str:
        amounts.append(parse_amount(m.group(0)))
        return f"_a{len(amounts) - 1}"

    expr = MONEY_RE.sub(take, expression)
    expr = expr.replace("%", "/100")
    currencies = {c for _, c in amounts if c}
    if len(currencies) > 1:
        raise CalcError(f"Mezcla de monedas ({', '.join(sorted(currencies))}): convierte primero.")
    values = {f"_a{i}": v for i, (v, _) in enumerate(amounts)}

    def ev(node: ast.AST):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
            return Decimal(str(node.value))
        if isinstance(node, ast.Name) and node.id in values:
            return values[node.id]
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            return OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
            return OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in OPS:
            return OPS[type(node.ops[0])](ev(node.left), ev(node.comparators[0]))
        raise CalcError("Solo se admiten montos, números y + - * / ( ) > < >= <= ==.")

    try:
        result = ev(ast.parse(expr.replace(",", "."), mode="eval"))
    except (SyntaxError, ZeroDivisionError) as exc:
        raise CalcError(f"Operación inválida: {exc}") from exc
    if isinstance(result, bool):
        return "verdadero" if result else "falso"
    return format_amount(result, currencies.pop() if currencies else "")


class CalcArgs(BaseModel):
    expresion: str = Field(
        description="Operación con fichas de montos y números, p. ej. 'MONTO_1 + MONTO_2', "
        "'MONTO_3 * 0.15', 'MONTO_1 > MONTO_4'"
    )


def build_calc_tool() -> BaseTool:
    async def calcular(expresion: str) -> str:
        try:
            return evaluate(expresion)
        except CalcError as exc:
            return f"Error: {exc}"

    return StructuredTool.from_function(
        coroutine=calcular,
        name="calcular",
        description=(
            "Calcula con montos ocultos (fichas MONTO_n) sin verlos: sumar, restar, multiplicar, "
            "dividir, porcentajes y comparar. Úsala siempre que necesites operar con montos."
        ),
        args_schema=CalcArgs,
    )
