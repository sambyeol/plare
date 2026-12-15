from __future__ import annotations

from typing import Any

import pytest

from plare.exception import ParsingError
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


def test_session_builds_the_same_tree_as_parse_and_closes() -> None:
    parser = make_positive_integer_parser()
    plus = PLUS("+", lineno=1, offset=0)
    number = NUM("7", lineno=1, offset=1)
    session = parser.start("pgm")
    session.offer(plus)
    session.offer(number)
    result = session.finish()

    expected = parser.parse("pgm", [plus, number])
    assert isinstance(result, Num) and isinstance(expected, Num)
    assert result.value == expected.value == 7
    with pytest.raises(RuntimeError):
        session.offer(number)
    with pytest.raises(RuntimeError):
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
    "tokens",
    [
        # Both APIs should report token=None, position=(1, 0), expected=[NUM, PLUS].
        [],
        # token=None, position=(3, 5), expected=[NUM]
        [PLUS("+", lineno=3, offset=5)],
        # token=PLUS at (2, 3), expected=[EOS]
        [NUM("1", lineno=1, offset=0), PLUS("+", lineno=2, offset=3)],
        # token=EOS at (1, 1), expected=[EOS]
        [NUM("1", lineno=1, offset=0), EOS("", lineno=1, offset=1)],
    ],
    ids=["empty", "incomplete", "unexpected-token", "explicit-eos"],
)
def test_session_errors_match_parse_and_close_the_session(tokens: list[Token]) -> None:
    parser = make_positive_integer_parser()
    with pytest.raises(ParsingError) as expected:
        parser.parse("pgm", tokens)

    session = parser.start("pgm")
    with pytest.raises(ParsingError) as actual:
        for token in tokens:
            session.offer(token)
        session.finish()

    assert str(actual.value) == str(expected.value)
    assert actual.value.token is expected.value.token
    assert actual.value.expected == expected.value.expected
    with pytest.raises(RuntimeError):
        session.finish()
    with pytest.raises(RuntimeError):
        session.offer(NUM("2", lineno=4, offset=0))


def test_session_cannot_replay_a_failed_semantic_action() -> None:
    # The empty production cannot supply the token required by Num.
    session = Parser({"root": [([], Num, [])]}, cache_dir=None).start("root")
    with pytest.raises(TypeError):
        session.finish()
    with pytest.raises(RuntimeError):
        session.finish()
