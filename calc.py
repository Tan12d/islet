"""Calculator page: type a sum, see the answer as you type; Enter keeps it in the history and copies it."""

import ast
import math
import operator
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from pages import PageWindow, label

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
FUNCS = {"sqrt": math.sqrt, "sin": lambda x: math.sin(math.radians(x)), "cos": lambda x: math.cos(math.radians(x)),
         "tan": lambda x: math.tan(math.radians(x)), "log": math.log10, "ln": math.log, "abs": abs, "round": round,
         "floor": math.floor, "ceil": math.ceil}
NAMES = {"pi": math.pi, "e": math.e}


def evaluate(text):
    """A safe calculator: numbers, + - × ÷ ^ %, brackets and a few functions. Raises ValueError."""
    src = re.sub(r"(?<=[\d)])\s*[xX]\s*(?=[\d(])", "*", text)   # 3x4 means 3*4
    src = src.replace("×", "*").replace("÷", "/").replace("^", "**").replace(",", "").replace("−", "-")
    src = src.strip().rstrip("=")
    if not src:
        raise ValueError("empty")
    if src.endswith("%"):   # "200*15%" -> 30
        src = src[:-1] + "/100"
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError:
        raise ValueError("Not a sum yet")

    def walk(n):
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            a, b = walk(n.left), walk(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 1000:
                raise ValueError("Too big")
            return OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            return -walk(n.operand) if isinstance(n.op, ast.USub) else walk(n.operand)
        if isinstance(n, ast.Name) and n.id in NAMES:
            return NAMES[n.id]
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in FUNCS and len(n.args) == 1:
            return FUNCS[n.func.id](walk(n.args[0]))
        raise ValueError("Not a sum")

    try:
        value = walk(tree)
    except ZeroDivisionError:
        raise ValueError("Can't divide by zero")
    except (OverflowError, TypeError):
        raise ValueError("Too big")
    return value


def pretty(v):
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return f"{int(v):,}"
        return f"{v:,.10g}"
    return f"{v:,}"


CALC_CSS = """
QLineEdit#calc { background: #000; border: 1px solid #3a3a3c; border-radius: 10px; padding: 8px 12px;
                 font-size: 18px; color: white; min-width: 0; }
QLineEdit#calc:focus { border: 1px solid #0A84FF; }
QLabel#answer { font-size: 30px; font-weight: 700; color: white; }
QLabel#hint { font-size: 12px; color: rgba(235,235,245,0.55); }
QLabel#err { font-size: 14px; color: rgba(235,235,245,0.45); }
QLabel#head { font-size: 13px; font-weight: 600; color: rgba(235,235,245,0.6); }
QListWidget#history { background: transparent; border: none; outline: 0; font-size: 13px; }
QListWidget#history::item { padding: 5px 8px; border-radius: 8px; color: #e5e5ea; }
QListWidget#history::item:hover { background: #1c1c1e; }
"""


class CalcPage(PageWindow):
    def __init__(self, family, settings, save):
        super().__init__(family)
        self.setStyleSheet(self.styleSheet() + CALC_CSS)
        self.settings, self.save = settings, save
        root = QHBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(24)
        left = QVBoxLayout()
        left.setSpacing(8)
        self.edit = QLineEdit()
        self.edit.setObjectName("calc")
        self.edit.setPlaceholderText("Type a sum, like 89+90 or 15% of 2400 → 2400*15%")
        self.edit.textChanged.connect(self.update_answer)
        self.edit.returnPressed.connect(self.keep)
        left.addWidget(self.edit)
        self.answer = label("", "answer")
        left.addWidget(self.answer)
        self.hint = label("Enter keeps it and copies it.", "hint")
        left.addWidget(self.hint)
        left.addStretch(1)
        root.addLayout(left, 3)
        right = QVBoxLayout()
        right.setSpacing(4)
        right.addWidget(label("History", "head"))
        self.history = QListWidget()
        self.history.setObjectName("history")
        self.history.itemClicked.connect(lambda it: self.edit.setText(it.data(Qt.UserRole)))
        right.addWidget(self.history, 1)
        root.addLayout(right, 2)
        self.fill_history()

    def update_answer(self, text):
        if not text.strip():
            self.answer.setText("")
            self.answer.setObjectName("answer")
            return
        try:
            self.answer.setText("= " + pretty(evaluate(text)))
            self.answer.setObjectName("answer")
        except ValueError as exc:
            self.answer.setText(str(exc))
            self.answer.setObjectName("err")
        self.answer.style().polish(self.answer)

    def keep(self):
        try:
            value = evaluate(self.edit.text())
        except ValueError:
            return
        result = pretty(value).replace(",", "")
        QApplication.clipboard().setText(result)
        hist = self.settings.setdefault("calc_history", [])
        hist.insert(0, [self.edit.text().strip(), result])
        del hist[20:]
        self.save(self.settings)
        self.fill_history()
        self.hint.setText(f"Copied {result}")
        self.edit.setText(result)
        self.edit.selectAll()

    def fill_history(self):
        self.history.clear()
        for expr, result in self.settings.get("calc_history", []):
            it = QListWidgetItem(f"{expr}  =  {result}")
            it.setData(Qt.UserRole, expr)
            self.history.addItem(it)
        if not self.history.count():
            it = QListWidgetItem("Sums you keep appear here")
            it.setFlags(Qt.NoItemFlags)
            self.history.addItem(it)

    def refresh(self):
        self.hint.setText("Enter keeps it and copies it.")
        self.activateWindow()
        self.edit.setFocus()
        self.edit.selectAll()


if __name__ == "__main__":
    for s, want in (("89+90", 179), ("2^10", 1024), ("2400*15%", 360), ("(1+2)*3", 9), ("sqrt(16)", 4),
                    ("10/4", 2.5), ("3×4", 12), ("-5+2", -3), ("1,000+1", 1001)):
        assert evaluate(s) == want, (s, evaluate(s))
    for bad in ("__import__('os')", "1/0", "abc", "2**99999", "open('x')"):
        try:
            evaluate(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    print("calc ok")
