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

        Each call creates the user state immediately. Matching starts when
        the caller requests the first token.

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

    The buffer checks a new mode when it next matches input. If a handler
    emitted several tokens, the buffer returns all of them before that match.

    Attributes:
        patterns: Compiled rules shared with the lexer.
        src: Remaining source text.
        mode: Name of the mode used for the next match.
        lineno: One-based line number of the next character to match.
        offset: Zero-based column of the next character to match.
        state: User state passed to handlers for this input.
        pending: Tokens still to return from the last match.
        ended: Whether the buffer has finished matching input.
        running: Whether the buffer is currently reading a token.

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
        if var not in lexer.patterns:
            raise LexingError(f"Unknown lexer mode {var!r}", 1, 0)
        self.patterns = lexer.patterns
        self.src: str = src
        self.mode = var
        self.lineno: int = 1
        self.offset: int = 0
        self.state: T = lexer.state_factory()
        self.pending: Iterator[Token] = iter(())
        self.ended = False
        self.running = False

    def __next__(self) -> Token:
        """Read one token from the input.

        Returns:
            The next token in source order.

        Raises:
            StopIteration: If no tokens remain.
            LexingError: If the current mode is unknown or no rule matches.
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
                if self.ended:
                    break

                patterns = self.patterns.get(self.mode)
                if patterns is None:
                    raise LexingError(
                        f"Unknown lexer mode {self.mode!r}", self.lineno, self.offset
                    )

                # Give end-of-input rules one opportunity to emit final tokens.
                self.ended = not self.src
                for regex, handler in patterns:
                    match = regex.match(self.src)
                    if match is not None:
                        break
                else:
                    if self.ended:
                        break
                    raise LexingError(
                        f"Unexpected character: {self.src[0]}", self.lineno, self.offset
                    )

                matched = match.group(0)
                logger.debug(
                    "Pattern matched: %s (from %s), %s", regex, self.mode, repr(matched)
                )
                self.src = self.src[len(matched) :]
                lineno, offset = self.lineno, self.offset
                newlines = matched.count("\n")
                if newlines:
                    self.lineno += newlines
                    self.offset = len(matched) - matched.rindex("\n") - 1
                else:
                    self.offset += len(matched)

                if isinstance(handler, type):
                    return handler(matched, lineno=lineno, offset=offset)
                result = (
                    handler
                    if isinstance(handler, str)
                    else handler(matched, self.state, lineno, offset)
                )
                if isinstance(result, Token):
                    return result
                if isinstance(result, list):
                    self.pending = iter(result)
                else:
                    self.mode = result
        except BaseException as error:
            self.ended = True
            self.pending = iter(())
            if isinstance(error, StopIteration):
                raise RuntimeError("Lexer callback raised StopIteration") from error
            raise
        finally:
            self.running = False
        raise StopIteration
