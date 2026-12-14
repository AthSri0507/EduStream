"""LaTeX in the board's text and in model replies becomes plain text (docs/BOARD_DESIGN.md §12.6)."""
import json

import pytest

from agents.mathtext import plain, plain_reply, protect
from agents.text import numbers_in


@pytest.mark.parametrize("latex, text", [
    (r"t = \frac{\bar{x} - \mu}{\sigma_{\bar{x}} / \sqrt{n}} = 2.284", "t = (x̄ - μ)/(σ_x̄ / √n) = 2.284"),
    (r"$\sigma_{\bar{x}}^2 = \frac{(116-106)^2 + \cdots}{n-1}$", "σ_x̄² = ((116-106)² + …)/(n-1)"),
    (r"H_{0}: \mu \leq 100 \quad \text{Reject } H_{0}", "H₀: μ ≤ 100 Reject H₀"),
    (r"z_{\alpha/2} = \pm 1.96", "z_(α/2) = ± 1.96"),
    (r"\frac12 \times \sqrt{npq} \implies x", "1/2 × √npq ⇒ x"),
    (r"\begin{array}{cc} 1 & 2 \\ 3 & 4 \end{array}", "1 & 2 3 & 4"),
    (r"\frac{a}{b", "a/b"), (r"\bar", ""), (r"x^", r"x^")])
def test_latex_becomes_plain_text_and_broken_latex_does_not_raise(latex, text):
    assert plain(latex) == text


def test_text_without_latex_is_unchanged():
    for text in (r'print "\n" after my_var and __init__', "costs $5 and $6", "x_1 is H_0", "a \\new path"):
        assert plain(text) == text
    assert plain(r"95\% sure", board=True) == "95% sure"


def test_numbers_survive_the_conversion():
    latex = r"\frac{116 - 106}{9.1} = 5^{2} \quad \sigma^{2} = 9.095"
    assert numbers_in(plain(latex)) == {"116", "106", "9.1", "9.095"}          # 5² is not the number 52


def test_single_backslashes_in_a_json_reply_are_kept_and_code_is_left_alone():
    reply = r'{"text": "t = \frac{\bar{x}}{\sigma} \neq \\alpha, \"yes\"\nnext", "code": "print(1)\n\treturn x_{1}"}'
    data = plain_reply(json.loads(protect(reply)))
    assert data == {"text": 't = x̄/σ ≠ α, "yes"\nnext', "code": "print(1)\n\treturn x_{1}"}
    for ok in ('{"a": "x\\ny\\tz \\u00e9 \\\\n"}', '{"a": ["\\"", "\\\\\\\\"]}'):
        assert json.loads(protect(ok)) == json.loads(ok)


def test_display_maths_markers_are_removed():
    """The board reader wraps whole lines in $$...$$ (seen in the 14 Dec run)."""
    from agents.mathtext import plain
    text = "$$z = 1.96 \\Rightarrow x = 39.84$$\n$$\\bar{x}_{c_1} = -1.96$$\nReject $H_0$ if $< 25$"
    out = plain(text, board=True)
    assert "$" not in out
    assert "z = 1.96 ⇒ x = 39.84" in out
    assert "Reject H₀" in out
