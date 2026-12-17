"""Regex-driven, stateful lexer for the Plare framework.

A ``Lexer`` is configured with a dictionary that maps *state names* to ordered
lists of ``(pattern, handler)`` pairs.  At each position in the input the lexer
tries each pattern for the current state in order; the first match wins.

Handler types
-------------
* ``str`` — transition to a new state without emitting a token.
* ``type[Token]`` subclass — construct one token from the matched text and emit
  it, then stay in the current state.
* ``Callable[[str, T, int, int], Token | str | list[Token]]`` — a function
  receiving ``(matched_text, user_state, lineno, offset)`` that can emit a
  single token, a list of tokens, or return a string to transition states.

Each ``LexBuffer`` creates its user state on first use and passes it to all
callable handlers.  If ``state_factory`` is omitted, the user state is ``None``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import cached_property
from typing import Callable

from plare.exception import LexingError
from plare.token import Token
from plare.utils import logger


class Lexer[T]:
    """Stateful lexer that tokenises a string according to named pattern states.

    Args:
        patterns: A dict mapping state name → ordered list of
            ``(regex_string, handler)`` pairs.  Patterns are compiled once at
            construction time.
        state_factory: Zero-argument callable that produces the initial user
            state object passed to callable handlers.  Defaults to
            ``lambda: None``.

    Example::

        lexer = Lexer({
            "start": [
                (r"\\d+", NUM),
                (r"\\+",  PLUS),
                (r" +",   "start"),  # skip whitespace by re-entering start
            ]
        })
        tokens = list(lexer.lex("start", "1 + 2"))
    """

    def __init__(
        self,
        patterns: dict[
            str,
            list[
                tuple[
                    str,
                    Callable[[str, T, int, int], Token | str | list[Token]]
                    | type[Token]
                    | str,
                ]
            ],
        ],
        state_factory: Callable[[], T] = lambda: None,
    ) -> None:
        self.patterns = {
            token: [(re.compile(r), pattern) for r, pattern in patterns[token]]
            for token in patterns
        }
        self.state_factory = state_factory
        logger.info("Lexer created")

    def lex(self, var: str, src: str) -> LexBuffer[T]:
        """Tokenise ``src`` starting in state ``var``.

        Scans ``src`` left-to-right.  At each position, the patterns for the
        current state are tried in order; the first match is consumed and its
        handler is invoked.  Unmatched input raises ``LexingError``.

        ``lineno`` and ``offset`` are tracked across newlines: ``lineno`` is
        1-based, ``offset`` resets to 0 at the start of each new line.

        Args:
            var: Name of the initial lexer state (must be a key in ``patterns``).
            src: Source string to tokenise.

        Returns:
            A new ``LexBuffer`` that reads tokens from ``src`` on demand.

        Raises:
            LexingError: If the initial mode is unknown.
        """
        return LexBuffer(self, var, src)


class LexBuffer[T](Iterator[Token]):
    """A single-pass token iterator for one input.

    Set ``mode`` before reading a token to select the rules for the next match.
    If a handler emitted several tokens, the buffer returns all of them before
    matching more input.  After the last token, ``next()`` raises ``StopIteration``.

    Example::

        buf = lexer.lex("start", "import pkg.item")
        keyword = next(buf)
        buf.mode = "module_path"
        path = next(buf)
    """

    def __init__(self, lexer: Lexer[T], var: str, src: str) -> None:
        self._scanner = _Scanner(lexer, var)
        self._tokens = self._scanner.scan(src)

    def __next__(self) -> Token:
        """Read one token, raising ``LexingError`` on unmatched input."""
        return next(self._tokens)

    @property
    def mode(self) -> str:
        """Current lexer mode. Assigning an unknown mode raises ``LexingError``."""
        return self._scanner.mode

    @mode.setter
    def mode(self, mode: str) -> None:
        self._scanner.set_mode(mode)

    @property
    def lineno(self) -> int:
        """One-based line number of the next character to match."""
        return self._scanner.lineno

    @property
    def offset(self) -> int:
        """Zero-based column of the next character to match."""
        return self._scanner.offset

    @property
    def state(self) -> T:
        """User state created on first access or when iteration begins."""
        return self._scanner.state


class _Scanner[T]:
    """Keep the scan state separate so the generator never holds its buffer."""

    def __init__(self, lexer: Lexer[T], mode: str) -> None:
        self.lexer = lexer
        self.lineno = 1
        self.offset = 0
        self.set_mode(mode)

    def set_mode(self, mode: str) -> None:
        if mode not in self.lexer.patterns:
            raise LexingError(f"Unknown lexer mode {mode!r}", self.lineno, self.offset)
        self.mode = mode

    @cached_property
    def state(self) -> T:
        return self.lexer.state_factory()

    def scan(self, src: str) -> Iterator[Token]:
        state = self.state
        ended = False

        while not ended:
            # Give an end-of-input rule one chance to emit final tokens.
            ended = not src

            for regex, pattern in self.lexer.patterns[self.mode]:
                match = regex.match(src)
                if match is None:
                    continue
                matched = match.group(0)
                logger.debug(
                    "Pattern matched: %s (from %s), %s", regex, self.mode, repr(matched)
                )
                lineno, offset = self.lineno, self.offset
                src = src[len(matched) :]
                newlines = matched.count("\n")
                self.lineno += newlines
                if newlines:
                    self.offset = len(matched) - matched.rindex("\n") - 1
                else:
                    self.offset += len(matched)
                match pattern:
                    case str():
                        self.set_mode(pattern)
                    case type():
                        yield pattern(matched, lineno=lineno, offset=offset)
                    case _:
                        token = pattern(matched, state, lineno, offset)
                        match token:
                            case Token():
                                yield token
                            case list():
                                yield from token
                            case _:
                                self.set_mode(token)
                break
            else:
                if src:
                    raise LexingError(
                        f"Unexpected character: {src[0]}", self.lineno, self.offset
                    )
