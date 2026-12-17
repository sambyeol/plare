"""Test step-by-step lexing and parser-controlled mode changes."""

from dataclasses import dataclass
from unittest.mock import Mock

import pytest

from plare.exception import LexingError, PlareException, PlareRuntimeError
from plare.lexer import LexBuffer, Lexer
from plare.parser import Parser
from plare.token import Token


class WORD(Token):
    def __init__(self, value: str, *, lineno: int, offset: int) -> None:
        super().__init__(value, lineno=lineno, offset=offset)
        self.value = value


class NUM(Token):
    def __init__(self, value: str, *, lineno: int, offset: int) -> None:
        super().__init__(value, lineno=lineno, offset=offset)
        self.value = int(value)


class MINUS(Token):
    pass


@dataclass
class Sub:
    left: NUM
    right: NUM


word_lexer = Lexer[None]({"start": [(r"\s+", "start"), (r"[a-z]+", WORD)]})


@dataclass
class Counter:
    count: int = 0


def count_word(text: str, state: Counter, lineno: int, offset: int) -> WORD:
    """Count a matched word in the buffer's user state.

    Args:
        text: Matched word.
        state: Counter for this input.
        lineno: Line where the match starts.
        offset: Column where the match starts.

    Returns:
        The word at its original position.
    """
    state.count += 1
    return WORD(text, lineno=lineno, offset=offset)


def test_buffer_tracks_mode_and_position_between_tokens() -> None:
    """Checks that each step exposes the next match's mode and position."""
    lexer = Lexer[None](
        {
            "start": [(r"\s+", "word")],
            "word": [(r"[a-z]+", WORD)],
            "number": [(r"\d+", NUM)],
        }
    )
    buf: LexBuffer[None] = lexer.lex("start", "\n  abc42")
    assert iter(buf) is buf
    assert (buf.mode, buf.lineno, buf.offset) == ("start", 1, 0)

    word = next(buf)
    assert isinstance(word, WORD) and word.value == "abc"
    assert (word.lineno, word.offset) == (2, 2)
    assert (buf.mode, buf.lineno, buf.offset) == ("word", 2, 5)
    assert buf.src == "42"

    buf.mode = "number"
    number = next(buf)
    assert isinstance(number, NUM) and number.value == 42
    assert (number.lineno, number.offset) == (2, 5)
    assert (buf.lineno, buf.offset) == (2, 7)
    assert buf.src == ""
    with pytest.raises(StopIteration):
        next(buf)
    assert buf.src is None
    assert list(buf) == []


def test_buffer_uses_the_supplied_line_and_column() -> None:
    """Check that a source fragment can start partway through a line."""
    buf = word_lexer.lex("start", "one\ntwo")
    buf.lineno = 12
    buf.offset = 4
    first = next(buf)
    assert (first.lineno, first.offset) == (12, 4)
    assert (buf.lineno, buf.offset) == (12, 7)
    second = next(buf)
    assert (second.lineno, second.offset) == (13, 0)
    assert (buf.lineno, buf.offset) == (13, 3)


def test_interleaved_buffers_create_user_state_at_lex_time() -> None:
    """Check that each buffer starts with its own replaceable user state."""
    factory = Mock(side_effect=Counter)
    lexer = Lexer[Counter](
        {"start": [(r".", count_word)], "skip": [(r".", "start")]}, factory
    )
    a = lexer.lex("start", "ab")
    factory.assert_called_once_with()
    b = lexer.lex("start", "xy")
    assert factory.call_count == 2
    assert a.state is not b.state
    b.mode = "skip"
    assert isinstance(next(a), WORD)
    assert a.state.count == 1
    assert b.mode == "skip" and b.offset == 0
    b.state = Counter(10)
    assert next(b).offset == 1
    assert next(a).offset == 1
    assert a.state.count == 2 and b.state.count == 11
    assert factory.call_count == 2


def split_letters(text: str, state: None, lineno: int, offset: int) -> list[Token]:
    """Split a single match into one token per letter.

    Args:
        text: Matched letters.
        state: Unused lexer state.
        lineno: Line where the match starts.
        offset: Column where the match starts.

    Returns:
        Letter tokens in source order.
    """
    return [WORD(c, lineno=lineno, offset=offset + i) for i, c in enumerate(text)]


def test_mode_change_preserves_tokens_from_a_single_match() -> None:
    """Checks that a mode change preserves tokens already produced by a match."""
    lexer = Lexer[None](
        {"letters": [(r"ab", split_letters)], "number": [(r"\d+", NUM)]}
    )
    buf = lexer.lex("letters", "ab3")
    assert next(buf).offset == 0
    assert buf.offset == 2
    buf.mode = "number"
    assert next(buf).offset == 1
    assert buf.offset == 2
    assert isinstance(next(buf), NUM)


def test_empty_token_list_continues_to_the_next_match() -> None:
    """Check that a match with no tokens does not end iteration."""
    lexer = Lexer[None]({"start": [(r"!", Mock(return_value=[])), (r"\w+", WORD)]})
    buf = lexer.lex("start", "!abc")
    token = next(buf)
    assert isinstance(token, WORD) and token.value == "abc"
    assert token.offset == 1


def test_empty_input_without_an_eof_rule() -> None:
    """Check that the first read exhausts empty input without an EOF rule."""
    buf = word_lexer.lex("start", "")
    assert buf.state is None
    assert buf.src == ""
    with pytest.raises(StopIteration):
        next(buf)
    assert buf.src is None


def test_empty_input_emits_all_final_tokens_once() -> None:
    """Checks that an empty input yields each token from its EOF rule once."""
    end = Mock(return_value=[WORD(value, lineno=1, offset=0) for value in ("a", "b")])
    lexer = Lexer[None]({"start": [(r"$", end)]})
    buf = lexer.lex("start", "")
    first = next(buf)
    assert isinstance(first, WORD) and first.value == "a"
    assert buf.src is None
    second = next(buf)
    assert isinstance(second, WORD) and second.value == "b"
    with pytest.raises(StopIteration):
        next(buf)
    with pytest.raises(StopIteration):
        next(buf)


def test_unknown_initial_mode_is_rejected_on_first_read() -> None:
    """Check that even empty input validates the mode on the first read."""
    buf = word_lexer.lex("unknown", "")
    with pytest.raises(LexingError, match="unknown") as error:
        next(buf)
    assert (error.value.lineno, error.value.offset) == (1, 0)


def test_initial_mode_can_be_corrected_before_first_read() -> None:
    """Check that the first match uses the current mode."""
    buf = word_lexer.lex("unknown", "abc")
    buf.mode = "start"
    token = next(buf)
    assert isinstance(token, WORD) and token.value == "abc"


def test_invalid_mode_is_rejected_at_the_next_match() -> None:
    """Check that the next match validates the mode before consuming input."""
    buf = word_lexer.lex("start", "abc def")
    next(buf)
    buf.mode = "unknown"
    with pytest.raises(LexingError) as error:
        next(buf)
    assert (error.value.lineno, error.value.offset) == (1, 3)
    assert (buf.lineno, buf.offset) == (1, 3)
    assert buf.src is None
    with pytest.raises(StopIteration):
        next(buf)


def test_buffer_stays_exhausted_after_handler_failure() -> None:
    """Checks that iteration ends after a handler raises an exception."""
    fail = Mock(side_effect=ValueError("invalid token"))
    buf = Lexer[None]({"start": [(r"!", fail), (r"\w+", WORD)]}).lex("start", "!abc")
    with pytest.raises(ValueError, match="invalid token"):
        next(buf)
    with pytest.raises(StopIteration):
        next(buf)


def test_handler_cannot_reenter_the_same_buffer() -> None:
    """Check that a recursive read raises a Plare error and ends iteration."""
    handler = Mock()
    buf = Lexer[None]({"start": [(r"!", handler), (r"\w+", WORD)]}).lex("start", "!abc")
    # The handler tries to read its return value from the same buffer.
    handler.side_effect = buf
    with pytest.raises(PlareException) as error:
        next(buf)
    assert isinstance(error.value, PlareRuntimeError)
    with pytest.raises(StopIteration):
        next(buf)


def test_handler_stop_iteration_is_not_end_of_input() -> None:
    """Check that a handler cannot silently truncate the token stream."""
    cause = StopIteration("invalid token")
    fail = Mock(side_effect=cause)
    buf = Lexer[None]({"start": [(r"!", fail), (r"\w+", WORD)]}).lex("start", "!abc")
    with pytest.raises(PlareRuntimeError) as error:
        next(buf)
    assert error.value.__cause__ is cause
    with pytest.raises(StopIteration):
        next(buf)


def test_parser_selects_lexer_mode_for_signed_numbers() -> None:
    """The first -2 is a signed literal and the second is a subtraction."""
    lexer = Lexer[None]({"number": [(r"-?\d+", NUM)], "operator": [(r"-", MINUS)]})
    lexbuf = lexer.lex("number", "-2-2")
    parser = Parser[Sub]({"expr": [([NUM, MINUS, NUM], Sub, [0, 2])]}, cache_dir=None)
    session = parser.start("expr")

    for token in lexbuf:
        session.offer(token)
        lexbuf.mode = "number" if session.can_shift(NUM) else "operator"

    result = session.finish()
    assert isinstance(result, Sub)
    assert (result.left.value, result.right.value) == (-2, 2)
