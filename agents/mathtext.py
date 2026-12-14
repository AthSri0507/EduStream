"""LaTeX in, plain text out (docs/BOARD_DESIGN.md §12.6). Pure functions.

The board reader writes maths in LaTeX and the notes are plain text. Two things went wrong in the run of 13 Dec:
  * the model copied LaTeX into its JSON reply with single backslashes, so "\\bar" and "\\frac" were read as JSON's
    \\b and \\f and the note said "rac{mu_": `protect` doubles those backslashes before the reply is parsed;
  * LaTeX reached the student as it is: `plain` writes it as "x̄ = 106", "σ/√n". It is applied to the board lines
    before a model sees them (they also get shorter) and to what a model writes, except code.
Text without a known LaTeX command or _{ ^{ is returned unchanged, so "\\n" and my_name in a Python lecture stay.
"""

from __future__ import annotations

import re

SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε", "theta": "θ",
    "lambda": "λ", "mu": "μ", "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "φ", "varphi": "φ", "chi": "χ",
    "omega": "ω", "eta": "η", "Delta": "Δ", "Sigma": "Σ", "Omega": "Ω", "Phi": "Φ", "Theta": "Θ", "Lambda": "Λ",
    "times": "×", "cdot": "·", "cdots": "…", "ldots": "…", "dots": "…", "pm": "±", "mp": "∓", "div": "÷",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "approx": "≈", "equiv": "≡", "sim": "~",
    "infty": "∞", "sum": "Σ", "prod": "∏", "int": "∫", "partial": "∂", "nabla": "∇", "in": "∈", "notin": "∉",
    "cup": "∪", "cap": "∩", "subset": "⊂", "forall": "∀", "exists": "∃", "therefore": "∴", "because": "∵",
    "Rightarrow": "⇒", "implies": "⇒", "Longrightarrow": "⇒", "rightarrow": "→", "to": "→", "leftarrow": "←",
    "Leftrightarrow": "⇔", "iff": "⇔", "uparrow": "↑", "downarrow": "↓", "lt": "<", "gt": ">",
    "quad": " ", "qquad": " ", "left": "", "right": "", "displaystyle": "", "limits": "",
    "log": "log", "ln": "ln", "sin": "sin", "cos": "cos", "tan": "tan", "exp": "exp", "max": "max", "min": "min",
    "lim": "lim"}
WRAPPERS = ("text", "textbf", "textit", "mathrm", "mathbf", "mathcal", "mathbb", "mathit", "operatorname", "boxed",
            "textcircled", "underline", "mbox")
ACCENTS = {"bar": "\u0304", "overline": "\u0304", "hat": "\u0302", "tilde": "\u0303", "vec": "\u20d7"}
FRACTIONS = ("frac", "dfrac", "tfrac")
KNOWN = {*SYMBOLS, *WRAPPERS, *ACCENTS, *FRACTIONS, "sqrt", "begin", "end"}
_COMMAND = re.compile(r"\\([A-Za-z]+)")
SUB, SUP = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉"), str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")

# Commands whose first letter is also a JSON escape. Left out: \ne \nu \to \tan, which can be a line break or a tab
# followed by a word in a code answer.
_ESCAPED = sorted((k for k in KNOWN if k[0] in "bfrtn" and k not in ("ne", "to", "tan")), key=len, reverse=True)
_PROTECT = re.compile(r"(?<!\\)((?:\\\\)*)\\(?=(?:" + "|".join(_ESCAPED) + r")(?![A-Za-z])"
                      r"|[^\"\\/bfnrtu]|u(?![0-9a-fA-F]{4}))")


def protect(source: str) -> str:
    """JSON text with the backslashes of LaTeX commands doubled, so the parser keeps them."""
    return _PROTECT.sub(lambda m: m[1] + "\\\\", source)


def _argument(text: str, i: int) -> tuple[str, int]:
    """(the {group} or single character starting at i, the position after it)."""
    while i < len(text) and text[i] == " ":
        i += 1
    if i >= len(text):
        return "", i
    if text[i] != "{":
        m = _COMMAND.match(text, i)
        return (m.group(0), m.end()) if m else (text[i], i + 1)
    depth = 0
    for j in range(i, len(text)):
        if text[j] in "{}" and (j == 0 or text[j - 1] != "\\"):
            depth += 1 if text[j] == "{" else -1
            if depth == 0:
                return text[i + 1:j], j + 1
    return text[i + 1:], len(text)


def _group(text: str) -> str:
    """Brackets around a part that would otherwise read differently in one line: (a - b)/c."""
    return text if re.fullmatch(r"[^\s+\-−/*=·×±,()]+|\([^()]*\)|√\([^()]*\)", text) else f"({text})"


def _script(body: str, mark: str, before: str) -> str:
    if body.isdigit() and not (mark == "^" and before.isdigit()):     # 5² would be read as the number 52
        return body.translate(SUB if mark == "_" else SUP)
    return mark + (body if re.fullmatch(r"[\w.,\u0300-\u036f]+", body) else f"({body})")


def _convert(text: str) -> str:
    out, i = "", 0
    while i < len(text):
        ch = text[i]
        if ch in "_^" and i + 1 < len(text) and out[-1:].strip():
            body, i = _argument(text, i + 1)
            out += _script(_convert(body).strip(), ch, out[-1:])
            continue
        if ch != "\\":
            out += "" if ch in "{}" else ch
            i += 1
            continue
        m = _COMMAND.match(text, i)
        if not m:                                                     # \% \{ \& keep the sign; \\ \, \( are layout
            sign = text[i + 1:i + 2]
            out += sign if sign and sign in "%{}&#_$" else " " if sign not in "()[]" else ""
            i += 2
            continue
        name, i = m.group(1), m.end()
        if name in FRACTIONS:
            top, i = _argument(text, i)
            bottom, i = _argument(text, i)
            out += f"{_group(_convert(top).strip())}/{_group(_convert(bottom).strip())}"
        elif name == "sqrt":
            if text[i:i + 1] == "[":
                i = text.find("]", i) + 1 or i
            body, i = _argument(text, i)
            out += "√" + _group(_convert(body).strip())
        elif name in ACCENTS:
            body, i = _argument(text, i)
            body = _convert(body).strip()
            out += body[:1] + ACCENTS[name] + body[1:] if body and body[1:2] in "_₀₁₂₃₄₅₆₇₈₉" else body
        elif name in WRAPPERS:
            body, i = _argument(text, i)
            out += _convert(body)
        elif name in ("begin", "end"):
            _, i = _argument(text, i)
            if name == "begin" and text[i:i + 1] == "{":              # the column layout of an array
                _, i = _argument(text, i)
            out += " "
        elif name in SYMBOLS:
            out += SYMBOLS[name]
        else:
            out += m.group(0)
    return out


def plain(text: str, board: bool = False) -> str:
    """The text with its LaTeX written as plain characters; unchanged when it holds none, unless it is the board
    reader's text, where a lone \\% or \\{ is LaTeX too."""
    if not board and not any(m in KNOWN for m in _COMMAND.findall(text)) and not re.search(r"[_^]\{", text):
        return text
    text = re.sub(r"\$\$(.+?)\$\$", r"\1", text, flags=re.S)
    text = re.sub(r"\$([^$\n]+)\$", r"\1", text)
    return "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in _convert(text).split("\n"))


def plain_reply(value, key: str = ""):
    """`plain` on every string of a model's JSON reply, except code."""
    if isinstance(value, str):
        return value if key == "code" else plain(value)
    if isinstance(value, list):
        return [plain_reply(v, key) for v in value]
    if isinstance(value, dict):
        return {k: plain_reply(v, k) for k, v in value.items()}
    return value
