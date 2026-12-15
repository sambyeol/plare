from __future__ import annotations

from functools import partial
from typing import Any

import pytest

from plare.exception import ParsingError
from plare.lexer import Lexer
from plare.parser import EOS, Parser, ParseSession
from plare.token import Token


class PLUS(Token):
    pass


class NUM(Token):
    value: int

    def __init__(self, value: str, *, lineno: int, offset: int) -> None:
        super().__init__(value, lineno=lineno, offset=offset)
        self.value = int(value)

    def __hash__(self) -> int:
        return hash(self.value) + super().__hash__()

    def __eq__(self, other: Any) -> bool:
        return (
            isinstance(other, self.__class__)
            and self.value == other.value
            and super().__eq__(other)
        )


class Tree:
    pass


class Num(Tree):
    def __init__(self, value: NUM, /) -> None:
        self.value = value.value


def make_positive_integer_parser() -> Parser[Tree]:
    return Parser[Tree](
        {
            "pgm": [
                (["exp"], None, [0]),
            ],
            "exp": [
                ([PLUS, "num"], None, [1]),
                (["num"], None, [0]),
            ],
            "num": [
                ([NUM], Num, [0]),
            ],
        },
        cache_dir=None,
    )


def test_parse_positive_integer_without_add():
    parser = make_positive_integer_parser()
    tree = parser.parse("pgm", [NUM("1", lineno=1, offset=0)])
    assert isinstance(tree, Num)
    assert tree.value == 1


def test_minimal_empty_rule_parser():
    parser = Parser({"pgm": [([], list[int], [])]}, cache_dir=None)
    parsed = parser.parse("pgm", [])
    assert isinstance(parsed, list)
    assert len(parsed) == 0


class LBRACKET(Token):
    pass


class RBRACKET(Token):
    pass


class COMMA(Token):
    pass


class IntList:
    items: list[int]

    def __init__(self, item: int, tail: IntList) -> None:
        self.items = [item, *tail.items]


class EmptyIntList(IntList):
    def __init__(self) -> None:
        self.items = []


def make_list_parser() -> Parser[IntList]:
    return Parser[IntList](
        {
            "list": [
                ([LBRACKET, "items", RBRACKET], None, [1]),
            ],
            "items": [
                ([NUM, COMMA, "items"], IntList, [0, 1]),
                ([], EmptyIntList, []),
            ],
        },
        cache_dir=None,
    )


def test_parse_empty_intlist():
    parser = make_list_parser()
    tree = parser.parse(
        "list",
        [
            LBRACKET("[", lineno=1, offset=0),
            RBRACKET("]", lineno=1, offset=1),
        ],
    )
    assert isinstance(tree, IntList)
    assert len(tree.items) == 0


def test_parse_stops_consuming_input_at_the_unexpected_token() -> None:
    parser = make_positive_integer_parser()
    unexpected = PLUS("+", lineno=1, offset=1)
    remaining = NUM("2", lineno=1, offset=2)
    tokens = iter([NUM("1", lineno=1, offset=0), unexpected, remaining])

    with pytest.raises(ParsingError, match="Unexpected token: PLUS") as error:
        parser.parse("pgm", tokens)

    assert error.value.token is unexpected
    assert next(tokens) is remaining


def test_session_can_shift_checks_only_the_immediate_action() -> None:
    session = make_list_parser().start("list")
    assert session.can_shift(LBRACKET)
    assert not session.can_shift(NUM)

    session.offer(LBRACKET("[", lineno=1, offset=0))
    # The closing bracket needs an empty reduction before it can shift.
    assert not session.can_shift(RBRACKET)
    assert session.can_shift(NUM)
    assert not session.can_shift(RBRACKET)

    session.offer(RBRACKET("]", lineno=1, offset=1))
    assert isinstance(session.finish(), EmptyIntList)


def test_session_returns_the_root_value_and_closes() -> None:
    parser = make_positive_integer_parser()
    plus = PLUS("+", lineno=1, offset=0)
    number = NUM("7", lineno=1, offset=1)
    session = parser.start("pgm")
    session.offer(plus)
    session.offer(number)
    result = session.finish()

    assert isinstance(result, Num)
    assert result.value == 7
    with pytest.raises(ParsingError, match="no longer accepting input"):
        session.can_shift(NUM)
    with pytest.raises(ParsingError, match="no longer accepting input") as error:
        session.offer(number)
    assert error.value.token is None
    assert (error.value.lineno, error.value.offset) == (0, 0)
    assert error.value.expected == []
    with pytest.raises(ParsingError, match="no longer accepting input"):
        session.finish()


def test_session_returns_a_token_passed_through_by_the_start_rule() -> None:
    parser = Parser[Tree]({"num": [([NUM], None, [0])]}, cache_dir=None)
    session = ParseSession(parser, "num")
    number = NUM("7", lineno=1, offset=0)
    session.offer(number)
    assert session.finish() is number


def test_sessions_keep_interleaved_inputs_independent() -> None:
    parser = make_list_parser()
    session = parser.start("list")
    session.offer(LBRACKET("[", lineno=1, offset=0))

    assert isinstance(parser.start("items").finish(), EmptyIntList)
    assert isinstance(parser.parse("items", []), EmptyIntList)

    # The closing bracket triggers an empty reduction before it shifts.
    session.offer(RBRACKET("]", lineno=1, offset=1))
    assert isinstance(session.finish(), EmptyIntList)


def test_session_rejects_unknown_start_rule_immediately() -> None:
    parser = make_positive_integer_parser()
    with pytest.raises(ParsingError, match="Unknown start rule 'typo'") as error:
        parser.start("typo")
    assert error.value.token is None
    assert (error.value.lineno, error.value.offset) == (0, 0)
    assert error.value.expected == []


@pytest.mark.parametrize(
    ("tokens", "position", "expected"),
    [
        ([], (1, 0), {NUM, PLUS}),
        ([PLUS("+", lineno=3, offset=5)], (3, 5), {NUM}),
    ],
    ids=["empty", "incomplete"],
)
def test_session_rejects_incomplete_input_and_closes(
    tokens: list[Token], position: tuple[int, int], expected: set[type[Token]]
) -> None:
    session = make_positive_integer_parser().start("pgm")
    for token in tokens:
        session.offer(token)

    with pytest.raises(ParsingError, match="Unexpected end of input") as error:
        session.finish()

    assert error.value.token is None
    assert (error.value.lineno, error.value.offset) == position
    assert set(error.value.expected) == expected
    with pytest.raises(ParsingError, match="no longer accepting input"):
        session.offer(NUM("2", lineno=4, offset=0))


@pytest.mark.parametrize(
    "token",
    [PLUS("+", lineno=2, offset=3), EOS("", lineno=1, offset=1)],
    ids=["unexpected-token", "explicit-eos"],
)
def test_session_rejects_an_unexpected_token_and_closes(token: Token) -> None:
    session = make_positive_integer_parser().start("pgm")
    session.offer(NUM("1", lineno=1, offset=0))

    with pytest.raises(
        ParsingError, match=f"Unexpected token: {type(token).__name__}"
    ) as error:
        session.offer(token)

    assert error.value.token is token
    assert (error.value.lineno, error.value.offset) == (token.lineno, token.offset)
    assert error.value.expected == [EOS]
    with pytest.raises(ParsingError, match="no longer accepting input"):
        session.finish()


def test_session_cannot_replay_a_failed_semantic_action() -> None:
    # The empty production cannot supply the token required by Num.
    session = Parser({"root": [([], Num, [])]}, cache_dir=None).start("root")
    assert not session.can_shift(EOS)
    with pytest.raises(TypeError):
        session.finish()
    with pytest.raises(ParsingError, match="no longer accepting input"):
        session.can_shift(EOS)
    with pytest.raises(ParsingError, match="no longer accepting input"):
        session.finish()


class IMPORT(Token):
    pass


class RETURN(Token):
    pass


class LBRACE(Token):
    pass


class RBRACE(Token):
    pass


class MODULE_PATH(Token):
    pass


class IDENT(Token):
    pass


class DOT(Token):
    pass


def select_name_mode(
    session: ParseSession[Token], matched: str, state: None, lineno: int, offset: int
) -> str:
    if session.can_shift(MODULE_PATH):
        return "module_path"
    return "field"


def test_can_shift_distinguishes_import_paths_from_field_access() -> None:
    """The same dotted names follow braces and commas in both statements."""
    parser = Parser[Token](
        {
            "body": [(["statement"], None, [0]), (["body", "statement"], None, [1])],
            "statement": [
                ([IMPORT, LBRACE, "paths", RBRACE], None, [0]),
                ([RETURN, LBRACE, "fields", RBRACE], None, [0]),
            ],
            "paths": [
                ([MODULE_PATH], None, [0]),
                (["paths", COMMA, MODULE_PATH], None, [2]),
            ],
            "fields": [
                (["field"], None, [0]),
                (["fields", COMMA, "field"], None, [2]),
            ],
            "field": [([IDENT, DOT, IDENT], None, [0])],
        },
        cache_dir=None,
    )
    session = parser.start("body")
    lexer = Lexer[None](
        {
            "start": [
                (r"\s+", "start"),
                (r"import\b", IMPORT),
                (r"return\b", RETURN),
                (r"\{", LBRACE),
                (r"\}", RBRACE),
                (r",", COMMA),
                # Choose a mode before consuming the first letter of a name.
                (r"(?=[a-z])", partial(select_name_mode, session)),
            ],
            "module_path": [(r"[a-z]+(?:\.[a-z]+)*", MODULE_PATH), (r"", "start")],
            "field": [(r"[a-z]+", IDENT), (r"\.", DOT), (r"", "start")],
        }
    )
    source = "import { pkg.item, pkg.util }\nreturn { pkg.item, pkg.util }"
    path_shifts: list[bool] = []
    for token in lexer.lex("start", source):
        session.offer(token)
        if isinstance(token, (LBRACE, COMMA)):
            path_shifts.append(session.can_shift(MODULE_PATH))

    assert path_shifts == [True, True, False, False]
    assert isinstance(session.finish(), RETURN)
