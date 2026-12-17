"""Tokenise source text with ordered regular expressions and named modes.

Configure a Lexer once and call its lex method for each input. Each call
returns an independent LexBuffer that reads tokens on demand.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from types import NoneType
from typing import Callable

from plare.exception import LexingError
from plare.token import Token
from plare.utils import logger


class Lexer[T]:
    """A lexer that applies the first matching rule in the current mode.

    A string handler changes the mode without emitting a token. A token
    class creates one token from the matched text. A callable receives
    (matched_text, user_state, lineno, offset) and returns a token, a list
    of tokens, or the name of the next mode.

    Attributes:
        patterns: Compiled rules in matching order for each mode.
        state_factory: Factory for the user state shared by one input's handlers.

    Example:
        >>> lexer = Lexer({"start": [(r"[0-9]+", Token), (r" +", "start")]})
        >>> [token.offset for token in lexer.lex("start", "12 34")]
        [0, 3]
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
        state_factory: Callable[[], T] = NoneType,
    ) -> None:
        """Compile the rules for each lexer mode.

        Args:
            patterns: Mapping from mode names to ordered (regex, handler) pairs.
            state_factory: Zero-argument callable that creates the user state
                for each input. The default returns None.
        """
        self.patterns = {
            token: [(re.compile(r), pattern) for r, pattern in patterns[token]]
            for token in patterns
        }
        self.state_factory = state_factory
        logger.info("Lexer created")

    def lex(self, var: str, src: str) -> LexBuffer[T]:
        """Create a token iterator for the given source string.

        Args:
            var: Name of the initial lexer mode.
            src: Source string to tokenise.

        Returns:
            A new LexBuffer that reads tokens on demand.

        Raises:
            LexingError: If the initial mode is unknown.
        """
        return LexBuffer(self, var, src)


class LexBuffer[T](Iterator[Token]):
    """A single-pass token iterator for one input.

    Set mode before reading a token to select the rules for the next match.
    If a handler emitted several tokens, the buffer returns all of them before
    matching more input.

    Attributes:
        lexer: Lexer that supplies the rules and user state factory.
        mode: Name of the mode used for the next match.
        lineno: One-based line number of the next character to match.
        offset: Zero-based column of the next character to match.
        state: User state shared by all handlers for this input.

    Example:
        >>> lexer = Lexer({
        ...     "word": [(r"[a-z]+", Token)],
        ...     "number": [(r"[0-9]+", Token)],
        ... })
        >>> buf = lexer.lex("word", "abc42")
        >>> next(buf).offset
        0
        >>> buf.mode = "number"
        >>> next(buf).offset
        3
    """

    def __init__(self, lexer: Lexer[T], var: str, src: str) -> None:
        """Prepare a buffer without consuming input.

        Args:
            lexer: Lexer that provides the rules and state factory.
            var: Name of the initial lexer mode.
            src: Source string to tokenise.

        Raises:
            LexingError: If the initial mode is unknown.
        """
        self.lexer = lexer
        self.src: str | None = src
        self.position: tuple[int, int] = (1, 0)
        self.mode = var
        self.pending: Iterator[Token] = iter(())
        self.running = False

    @property
    def mode(self) -> str:
        """The lexer mode used for the next match."""
        return self.var

    @mode.setter
    def mode(self, mode: str) -> None:
        """Select the rules for the next match.

        Args:
            mode: Name of a mode defined by the lexer.

        Raises:
            LexingError: If the mode is unknown.
        """
        if mode not in self.lexer.patterns:
            raise LexingError(f"Unknown lexer mode {mode!r}", self.lineno, self.offset)
        self.var = mode

    @property
    def lineno(self) -> int:
        """One-based line number of the next character to match."""
        return self.position[0]

    @property
    def offset(self) -> int:
        """Zero-based column of the next character to match."""
        return self.position[1]

    @property
    def state(self) -> T:
        """User state created on first access or when iteration begins."""
        if not hasattr(self, "user_state"):
            self.user_state = self.lexer.state_factory()
        return self.user_state

    def __next__(self) -> Token:
        """Read one token from the input.

        Returns:
            The next token in source order.

        Raises:
            StopIteration: If no tokens remain.
            LexingError: If no rule matches or a handler selects an unknown mode.
            ValueError: If the buffer is already processing a match.
            RuntimeError: If a callback raises StopIteration.
        """
        if self.running:
            raise ValueError("LexBuffer is already executing")

        self.running = True
        try:
            while True:
                token = next(self.pending, None)
                if token is not None:
                    return token
                if self.src is None:
                    break

                state = self.state
                src = self.src
                for regex, handler in self.lexer.patterns[self.mode]:
                    match = regex.match(src)
                    if match is not None:
                        break
                else:
                    if not src:
                        self.src = None
                        break
                    raise LexingError(
                        f"Unexpected character: {src[0]}", self.lineno, self.offset
                    )

                matched = match.group(0)
                logger.debug(
                    "Pattern matched: %s (from %s), %s", regex, self.mode, repr(matched)
                )
                # An empty string still allows one final match at end of input.
                self.src = src[len(matched) :] if src else None
                lineno, offset = self.position
                newlines = matched.count("\n")
                if newlines:
                    self.position = (
                        lineno + newlines,
                        len(matched) - matched.rindex("\n") - 1,
                    )
                else:
                    self.position = lineno, offset + len(matched)

                if isinstance(handler, type):
                    return handler(matched, lineno=lineno, offset=offset)
                result = (
                    handler
                    if isinstance(handler, str)
                    else handler(matched, state, lineno, offset)
                )
                if isinstance(result, Token):
                    return result
                if isinstance(result, list):
                    self.pending = iter(result)
                else:
                    self.mode = result
        except BaseException as error:
            self.src = None
            self.pending = iter(())
            if isinstance(error, StopIteration):
                raise RuntimeError("Lexer callback raised StopIteration") from error
            raise
        finally:
            self.running = False
        raise StopIteration
