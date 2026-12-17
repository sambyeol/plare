# Plare

A lexer/parser framework for Python 3.12+.
Plare lets you define a tokeniser and an LALR(1) parser using plain Python
classes and dictionaries — no code generation, no external grammar files.

## Features

- **Stateful lexer** — regex-driven, named states let you switch tokenisation
  modes mid-stream (e.g., to skip comments)
- **LALR(1) parser** — efficient shift/reduce parser with automatic conflict
  detection
- **Persistent parse-table cache** — automatically skip repeated LALR table construction
- **Operator precedence** — resolve shift/reduce conflicts by setting
  `precedence` and `associative` class variables on token classes
- **No build step** — install and import

## Installation

```bash
pip install plare
```

## Quick Example

```python
from plare.lexer import Lexer
from plare.parser import Parser
from plare.token import Token


class NUM(Token):
    def __init__(self, value: str, *, lineno: int, offset: int) -> None:
        super().__init__(value, lineno=lineno, offset=offset)
        self.value = int(value)


class PLUS(Token):
    pass


class Exp:
    value: int


class Const(Exp):
    def __init__(self, number: NUM) -> None:
        self.value = number.value


class Add(Exp):
    def __init__(self, left: Exp, right: Exp) -> None:
        self.value = left.value + right.value


lexer: Lexer[None] = Lexer({"start": [(r"\d+", NUM), (r"\+", PLUS), (r" +", "start")]})
parser: Parser[Exp] = Parser(
    {"exp": [(["exp", PLUS, "exp"], Add, [0, 2]), ([NUM], Const, [0])]}
)
result = parser.parse("exp", lexer.lex("start", "1 + 2"))
assert isinstance(result, Exp)
print(result.value)  # 3
```

## Reading One Token at a Time

`lexer.lex(var, src)` returns a `LexBuffer`. Use `next(buf)` to read one token or iterate over the remaining tokens with a `for` loop. After the last token, `next(buf)` raises `StopIteration`.

Set `buf.mode` to choose the rules for the next match. Tokens already produced by a handler are returned in order before the next match. `buf.lineno` and `buf.offset` point to the next character to scan, and `buf.state` gives you the user state shared by this input's handlers.

The example below reuses the parser above. It reads `-3` as a signed number, then switches to operator mode so that `+` is a separate token. `can_shift(NUM)` checks whether the parser can shift a number immediately.

```python
signed_lexer = Lexer[None](
    {"number": [(r"[+-]?\d+", NUM)], "operator": [(r"\+", PLUS)]}
)
buf = signed_lexer.lex("number", "-3+2")
session = parser.start("exp")
for token in buf:
    session.offer(token)
    buf.mode = "number" if session.can_shift(NUM) else "operator"

result = session.finish()
assert isinstance(result, Exp)
print(result.value)  # -1
```

## Examples

- [`examples/calc/`](examples/calc/) — integer arithmetic with operator precedence
- [`examples/sum_of_list/`](examples/sum_of_list/) — list parsing with recursive grammar
