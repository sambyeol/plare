"""Advanced lexer tests covering scenarios not in test_lexer.py.

Covers: multiline position tracking, column accuracy after whitespace,
block-comment state machine, string-literal state machine, user_state threading,
error position inside a non-start state, and various edge cases.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import GeneratorType, NoneType
from unittest.mock import Mock

import pytest

from plare.exception import LexingError, PlareException, PlareRuntimeError
from plare.lexer import LexBuffer, Lexer
from plare.token import Token

# ---------------------------------------------------------------------------
# Shared token classes
# ---------------------------------------------------------------------------


class WORD(Token):
    def __init__(self, value: str, *, lineno: int, offset: int) -> None:
        super().__init__(value, lineno=lineno, offset=offset)
        self.value = value


class NUM_A(Token):
    def __init__(self, value: str, *, lineno: int, offset: int) -> None:
        super().__init__(value, lineno=lineno, offset=offset)
        self.value = int(value)


# Lexer that recognises lowercase words; skips newlines and horizontal whitespace.
word_lexer: Lexer[None] = Lexer(
    {
        "start": [
            (r"\n", "start"),
            (r"[ \t]+", "start"),
            (r"[a-z]+", WORD),
        ]
    }
)

# ---------------------------------------------------------------------------
# Section 1: Multiline lineno tracking
# ---------------------------------------------------------------------------


def test_multiline_lineno() -> None:
    """Three words on separate lines each have lineno 1, 2, 3."""
    tokens = list(word_lexer.lex("start", "aa\nbb\ncc"))
    assert len(tokens) == 3
    assert tokens[0].lineno == 1
    assert tokens[1].lineno == 2
    assert tokens[2].lineno == 3


def test_multiline_lineno_blank_lines() -> None:
    """Blank lines between tokens still increment lineno correctly."""
    tokens = list(word_lexer.lex("start", "aa\n\nbb"))
    assert len(tokens) == 2
    assert tokens[0].lineno == 1
    assert tokens[1].lineno == 3


def test_second_line_offset_zero() -> None:
    """First token on a new line has offset=0 after the newline resets the column."""
    tokens = list(word_lexer.lex("start", "ab\ncd"))
    assert len(tokens) == 2
    assert tokens[1].lineno == 2
    assert tokens[1].offset == 0


def test_mid_line_offset() -> None:
    """A token after leading spaces on the same line has the correct column offset."""
    tokens = list(word_lexer.lex("start", "ab  cd"))
    assert len(tokens) == 2
    assert tokens[0].offset == 0
    assert tokens[1].offset == 4


def test_second_line_mid_offset() -> None:
    """A token after leading spaces on line 2 has the right column offset."""
    tokens = list(word_lexer.lex("start", "ab\n   cd"))
    assert len(tokens) == 2
    assert tokens[1].lineno == 2
    assert tokens[1].offset == 3


def test_tab_counts_as_one_column() -> None:
    """A tab character advances the column offset by exactly one."""
    tokens = list(word_lexer.lex("start", "\tab"))
    assert len(tokens) == 1
    assert tokens[0].offset == 1


# ---------------------------------------------------------------------------
# Section 2: Block-comment state machine
# ---------------------------------------------------------------------------

# Lexer with C-style /* ... */ block comments:
#   start → on "/*" → comment state
#   comment → on "*/" → back to start
block_comment_lexer: Lexer[None] = Lexer(
    {
        "start": [
            (r"/\*", "comment"),
            (r"[ \t\n]+", "start"),
            (r"\d+", NUM_A),
        ],
        "comment": [
            (r"\*/", "start"),
            (r"[^*]+", "comment"),
            (r"\*(?!/)", "comment"),
        ],
    }
)


def test_block_comment_ignored() -> None:
    """/* ... */ is consumed without emitting any token."""
    tokens = list(block_comment_lexer.lex("start", "/* hello */ 42"))
    assert len(tokens) == 1
    assert isinstance(tokens[0], NUM_A)
    assert tokens[0].value == 42


def test_block_comment_between_tokens() -> None:
    """Tokens before and after a block comment are both captured."""
    tokens = list(block_comment_lexer.lex("start", "1 /* skip */ 2"))
    assert len(tokens) == 2
    assert isinstance(tokens[0], NUM_A) and tokens[0].value == 1
    assert isinstance(tokens[1], NUM_A) and tokens[1].value == 2


def test_block_comment_multiline_advances_lineno() -> None:
    """A comment spanning two lines gives the token after it lineno=2."""
    tokens = list(block_comment_lexer.lex("start", "/* line1\nline2 */ 99"))
    assert len(tokens) == 1
    assert isinstance(tokens[0], NUM_A)
    assert tokens[0].lineno == 2


def test_block_comment_unclosed_silently_ends() -> None:
    """An unclosed /* reaches EOF without raising — the lexer exits regardless of state.

    The Lexer has no concept of a "required end state", so EOF in the middle of
    a comment simply terminates tokenisation.  Only the token before the comment
    is emitted.
    """
    tokens = list(block_comment_lexer.lex("start", "1 /* unclosed"))
    assert len(tokens) == 1
    assert isinstance(tokens[0], NUM_A) and tokens[0].value == 1


def test_block_comment_adjacent_to_token() -> None:
    """A comment immediately adjacent (no space) to a number is handled correctly."""
    tokens = list(block_comment_lexer.lex("start", "/*x*/7"))
    assert len(tokens) == 1
    assert isinstance(tokens[0], NUM_A) and tokens[0].value == 7


# ---------------------------------------------------------------------------
# Section 3: String-literal state machine
# ---------------------------------------------------------------------------


class STR(Token):
    def __init__(self, value: str, *, lineno: int, offset: int) -> None:
        super().__init__(value, lineno=lineno, offset=offset)
        self.content = value


def make_str(matched: str, state: None, lineno: int, offset: int) -> STR:
    return STR(matched[1:-1], lineno=lineno, offset=offset)


str_lexer: Lexer[None] = Lexer(
    {
        "start": [
            (r"[ \t]+", "start"),
            (r'"[^"]*"', make_str),
        ]
    }
)


def test_string_literal_single() -> None:
    """A double-quoted string produces a single STR token with inner content."""
    tokens = list(str_lexer.lex("start", '"hello world"'))
    assert len(tokens) == 1
    assert isinstance(tokens[0], STR)
    assert tokens[0].content == "hello world"


def test_string_literal_multiple() -> None:
    """Two adjacent strings produce two separate STR tokens."""
    tokens = list(str_lexer.lex("start", '"foo" "bar"'))
    assert len(tokens) == 2
    assert isinstance(tokens[0], STR) and tokens[0].content == "foo"
    assert isinstance(tokens[1], STR) and tokens[1].content == "bar"


def test_string_literal_offset() -> None:
    """The STR token's offset points to the opening quote character."""
    tokens = list(str_lexer.lex("start", '   "hi"'))
    assert len(tokens) == 1
    assert tokens[0].offset == 3


def test_string_literal_empty() -> None:
    """An empty string literal produces a STR token with content == ''."""
    tokens = list(str_lexer.lex("start", '""'))
    assert len(tokens) == 1
    assert isinstance(tokens[0], STR)
    assert tokens[0].content == ""


# ---------------------------------------------------------------------------
# Section 4: user_state threading
# ---------------------------------------------------------------------------


@dataclass
class Counter:
    count: int = 0


class TOK_US(Token):
    pass


def test_user_state_is_threaded() -> None:
    """A callable handler receives and mutates the user state across all calls."""
    counter = Counter()

    def handler(matched: str, state: Counter, lineno: int, offset: int) -> TOK_US:
        state.count += 1
        return TOK_US(matched, lineno=lineno, offset=offset)

    lexer: Lexer[Counter] = Lexer(
        {"start": [(r"\w+", handler), (r" +", "start")]},
        state_factory=lambda: counter,
    )
    tokens = list(lexer.lex("start", "a b c"))
    assert len(tokens) == 3
    assert counter.count == 3


def test_user_state_factory_called_per_lex() -> None:
    """state_factory is called once per lex() invocation, not per token."""
    call_count = 0

    def factory() -> None:
        nonlocal call_count
        call_count += 1

    lexer: Lexer[None] = Lexer(
        {"start": [(r"\w+", WORD), (r" +", "start")]},
        state_factory=factory,
    )
    list(lexer.lex("start", "a b"))
    list(lexer.lex("start", "c d"))
    assert call_count == 2


# ---------------------------------------------------------------------------
# Section 5: Edge cases
# ---------------------------------------------------------------------------


def test_empty_input_produces_no_tokens() -> None:
    """An empty string yields no tokens."""
    lexer: Lexer[None] = Lexer({"start": [(r"\d+", NUM_A)]})
    tokens = list(lexer.lex("start", ""))
    assert tokens == []


def test_single_char_token_position() -> None:
    """A single-character token has lineno=1 and offset=0."""

    class PLUS_EC(Token):
        pass

    lexer: Lexer[NoneType] = Lexer({"start": [(r"\+", PLUS_EC)]}, NoneType)
    tokens = list(lexer.lex("start", "+"))
    assert len(tokens) == 1
    assert tokens[0].lineno == 1
    assert tokens[0].offset == 0


def test_lex_error_reports_correct_position() -> None:
    """LexingError carries the correct lineno and offset of the unrecognised character."""
    with pytest.raises(LexingError) as exc_info:
        list(word_lexer.lex("start", "aa\nbb\n@"))
    err = exc_info.value
    assert err.lineno == 3
    assert err.offset == 0


def test_lex_error_mid_line_offset() -> None:
    """LexingError offset matches the column of the bad character within its line."""
    with pytest.raises(LexingError) as exc_info:
        list(word_lexer.lex("start", "abc @"))
    err = exc_info.value
    assert err.lineno == 1
    assert err.offset == 4


def test_multiple_tokens_same_line() -> None:
    """Several tokens on one line have monotonically increasing offsets."""
    tokens = list(word_lexer.lex("start", "ab cd ef"))
    assert len(tokens) == 3
    assert tokens[0].offset < tokens[1].offset < tokens[2].offset
    assert tokens[0].lineno == tokens[1].lineno == tokens[2].lineno == 1


# ---------------------------------------------------------------------------
# Section 6: Stepping through an input
# ---------------------------------------------------------------------------


def test_buffer_tracks_mode_and_position_between_tokens() -> None:
    """Checks that each step exposes the next match's mode and position."""
    lexer = Lexer[None](
        {
            "start": [(r"\s+", "word")],
            "word": [(r"[a-z]+", WORD)],
            "number": [(r"\d+", NUM_A)],
        }
    )
    buf: LexBuffer[None] = lexer.start("start", "\n  abc42")
    assert iter(buf) is buf
    assert (buf.mode, buf.lineno, buf.offset) == ("start", 1, 0)

    word = next(buf)
    assert isinstance(word, WORD) and word.value == "abc"
    assert (word.lineno, word.offset) == (2, 2)
    assert (buf.mode, buf.lineno, buf.offset) == ("word", 2, 5)
    assert buf.src == "42"

    buf.mode = "number"
    number = next(buf)
    assert isinstance(number, NUM_A) and number.value == 42
    assert (number.lineno, number.offset) == (2, 5)
    assert (buf.lineno, buf.offset) == (2, 7)
    assert buf.src == ""
    with pytest.raises(StopIteration):
        next(buf)
    assert buf.src is None
    assert list(buf) == []


def test_buffer_uses_the_supplied_line_and_column() -> None:
    """Check that a source fragment can start partway through a line."""
    buf = word_lexer.start("start", "one\ntwo")
    buf.lineno = 12
    buf.offset = 4
    first = next(buf)
    assert (first.lineno, first.offset) == (12, 4)
    assert (buf.lineno, buf.offset) == (12, 7)
    second = next(buf)
    assert (second.lineno, second.offset) == (13, 0)
    assert (buf.lineno, buf.offset) == (13, 3)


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


def test_interleaved_buffers_create_user_state_at_start() -> None:
    """Check that each buffer starts with its own replaceable user state."""
    factory = Mock(side_effect=Counter)
    lexer = Lexer[Counter](
        {"start": [(r".", count_word)], "skip": [(r".", "start")]}, factory
    )
    a = lexer.start("start", "ab")
    factory.assert_called_once_with()
    b = lexer.start("start", "xy")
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


def test_match_rule_consumes_one_match_at_a_time() -> None:
    """A mode switch, a multi-token match and EOF each take one call."""
    lexer = Lexer[None](
        {
            "start": [(r"\n", "letters")],
            "letters": [(r"[a-z]+", split_letters), (r"$", WORD)],
        }
    )
    buf = lexer.start("start", "\nab")
    assert buf.match_rule() is None
    assert (buf.mode, buf.lineno, buf.offset) == ("letters", 2, 0)

    letters = buf.match_rule()
    assert isinstance(letters, list)
    assert [token.offset for token in letters] == [0, 1]
    end = buf.match_rule()
    assert isinstance(end, WORD) and (end.lineno, end.offset) == (2, 2)
    assert buf.match_rule() is None


def test_match_rule_reports_unknown_mode_at_current_position() -> None:
    buf = word_lexer.start("start", "abc")
    assert isinstance(buf.match_rule(), WORD)
    buf.mode = "missing"
    with pytest.raises(LexingError, match="missing") as error:
        buf.match_rule()
    assert (error.value.lineno, error.value.offset) == (1, 3)


def test_mode_change_preserves_tokens_from_a_single_match() -> None:
    """Checks that a mode change preserves tokens already produced by a match."""
    lexer = Lexer[None](
        {"letters": [(r"ab", split_letters)], "number": [(r"\d+", NUM_A)]}
    )
    buf = lexer.start("letters", "ab3")
    assert next(buf).offset == 0
    assert buf.offset == 2
    buf.mode = "number"
    assert next(buf).offset == 1
    assert buf.offset == 2
    assert isinstance(next(buf), NUM_A)


def test_empty_token_list_continues_to_the_next_match() -> None:
    """Check that a match with no tokens does not end iteration."""
    lexer = Lexer[None]({"start": [(r"!", Mock(return_value=[])), (r"\w+", WORD)]})
    buf = lexer.start("start", "!abc")
    token = next(buf)
    assert isinstance(token, WORD) and token.value == "abc"
    assert token.offset == 1


def test_empty_input_without_an_eof_rule() -> None:
    """Check that the first read exhausts empty input without an EOF rule."""
    buf = word_lexer.start("start", "")
    assert buf.state is None
    assert buf.src == ""
    with pytest.raises(StopIteration):
        next(buf)
    assert buf.src is None


def test_empty_input_emits_all_final_tokens_once() -> None:
    """Checks that an empty input yields each token from its EOF rule once."""
    end = Mock(return_value=[WORD(value, lineno=1, offset=0) for value in ("a", "b")])
    lexer = Lexer[None]({"start": [(r"$", end)]})
    buf = lexer.start("start", "")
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
    buf = word_lexer.start("unknown", "")
    with pytest.raises(LexingError, match="unknown") as error:
        next(buf)
    assert (error.value.lineno, error.value.offset) == (1, 0)


def test_initial_mode_can_be_corrected_before_first_read() -> None:
    """Check that the first match uses the current mode."""
    buf = word_lexer.start("unknown", "abc")
    buf.mode = "start"
    token = next(buf)
    assert isinstance(token, WORD) and token.value == "abc"


def test_invalid_mode_is_rejected_at_the_next_match() -> None:
    """Check that the next match validates the mode before consuming input."""
    buf = word_lexer.start("start", "abc def")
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
    buf = Lexer[None]({"start": [(r"!", fail), (r"\w+", WORD)]}).start("start", "!abc")
    with pytest.raises(ValueError, match="invalid token"):
        next(buf)
    with pytest.raises(StopIteration):
        next(buf)


def test_handler_cannot_reenter_the_same_buffer() -> None:
    """Check that a recursive read raises a Plare error and ends iteration."""
    handler = Mock()
    buf = Lexer[None]({"start": [(r"!", handler), (r"\w+", WORD)]}).start(
        "start", "!abc"
    )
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
    buf = Lexer[None]({"start": [(r"!", fail), (r"\w+", WORD)]}).start("start", "!abc")
    with pytest.raises(PlareRuntimeError) as error:
        next(buf)
    assert error.value.__cause__ is cause
    with pytest.raises(StopIteration):
        next(buf)


# ---------------------------------------------------------------------------
# Section 7: Generator compatibility
# ---------------------------------------------------------------------------


def test_lex_uses_current_rules_between_matches() -> None:
    lexer = Lexer[None]({"start": [(r"[a-z]+", WORD)]})
    tokens = lexer.lex("start", "abc42")
    assert isinstance(next(tokens), WORD)
    lexer.patterns = Lexer[None]({"start": [(r"\d+", NUM_A)]}).patterns
    assert isinstance(next(tokens), NUM_A)


def test_lex_creates_state_only_when_the_generator_is_read() -> None:
    factory = Mock(side_effect=Counter)
    lexer = Lexer[Counter]({"start": [(r".", count_word)]}, factory)
    unused = lexer.lex("start", "ab")
    unused.close()
    tokens = lexer.lex(var="start", src="ab")
    factory.assert_not_called()
    assert isinstance(tokens, GeneratorType)
    assert tokens.send(None).offset == 0
    factory.assert_called_once_with()
    tokens.close()
    with pytest.raises(StopIteration):
        next(tokens)


def test_lex_can_throw_into_a_multi_token_match() -> None:
    lexer = Lexer[None]({"start": [(r"[a-z]+", split_letters)]})
    tokens = lexer.lex("start", "abc")
    assert next(tokens).offset == 0
    assert tokens.send(None).offset == 1
    with pytest.raises(ValueError, match="cancel"):
        tokens.throw(ValueError("cancel"))
    with pytest.raises(StopIteration):
        next(tokens)


def test_lex_rejects_reentry_with_a_generator_error() -> None:
    handler = Mock()
    lexer = Lexer[None]({"start": [(r"!", handler)]})
    tokens = lexer.lex("start", "!")
    handler.side_effect = tokens
    with pytest.raises(ValueError):
        next(tokens)
    with pytest.raises(StopIteration):
        next(tokens)


@pytest.mark.parametrize("mode", ["missing", "start"])
def test_lex_preserves_key_error_for_unknown_modes(mode: str) -> None:
    lexer = Lexer[None]({"start": [(r"!", "missing")]})
    tokens = lexer.lex(mode, "!")
    with pytest.raises(KeyError, match="missing"):
        next(tokens)


def test_lex_reports_stop_iteration_from_a_handler_as_runtime_error() -> None:
    cause = StopIteration("invalid token")
    lexer = Lexer[None]({"start": [(r"!", Mock(side_effect=cause))]})
    tokens = lexer.lex("start", "!")
    with pytest.raises(RuntimeError) as error:
        next(tokens)
    assert error.value.__cause__ is cause
    with pytest.raises(StopIteration):
        next(tokens)
