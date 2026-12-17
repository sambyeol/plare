"""Tokenise source text with ordered regular expressions and named modes.

Configure a Lexer once and call its lex method for each input. Each call
returns an independent LexBuffer that reads tokens on demand.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import cached_property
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
        scanner: Scanner that tracks the mode, position and user state.
        tokens: Iterator over the tokens produced by the scanner.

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
        self.scanner = Scanner(lexer, var)
        self.tokens = self.scanner.scan(src)

    def __next__(self) -> Token:
        """Read one token from the input.

        Returns:
            The next token in source order.

        Raises:
            StopIteration: If no tokens remain.
            LexingError: If no rule matches or a handler selects an unknown mode.
        """
        return next(self.tokens)

    @property
    def mode(self) -> str:
        """The lexer mode used for the next match."""
        return self.scanner.mode

    @mode.setter
    def mode(self, mode: str) -> None:
        """Select the rules for the next match.

        Args:
            mode: Name of a mode defined by the lexer.

        Raises:
            LexingError: If the mode is unknown.
        """
        self.scanner.set_mode(mode)

    @property
    def lineno(self) -> int:
        """One-based line number of the next character to match."""
        return self.scanner.lineno

    @property
    def offset(self) -> int:
        """Zero-based column of the next character to match."""
        return self.scanner.offset

    @property
    def state(self) -> T:
        """User state created on first access or when iteration begins."""
        return self.scanner.state


class Scanner[T]:
    """Tracks one input without retaining a reference to its LexBuffer.

    Attributes:
        lexer: Lexer that supplies the compiled rules and state factory.
        mode: Name of the current lexer mode.
        lineno: One-based line number of the next character.
        offset: Zero-based column of the next character.
    """

    def __init__(self, lexer: Lexer[T], mode: str) -> None:
        """Initialise the scanner at the beginning of the input.

        Args:
            lexer: Lexer that defines the available modes.
            mode: Name of the initial lexer mode.

        Raises:
            LexingError: If the initial mode is unknown.
        """
        self.lexer = lexer
        self.lineno = 1
        self.offset = 0
        self.set_mode(mode)

    def set_mode(self, mode: str) -> None:
        """Change the mode without advancing the input.

        Args:
            mode: Name of the mode to select.

        Raises:
            LexingError: If the mode is unknown.
        """
        if mode not in self.lexer.patterns:
            raise LexingError(f"Unknown lexer mode {mode!r}", self.lineno, self.offset)
        self.mode = mode

    @cached_property
    def state(self) -> T:
        """The user state shared by all handlers for this input."""
        return self.lexer.state_factory()

    def scan(self, src: str) -> Iterator[Token]:
        """Match rules in the current mode until the input is exhausted.

        Args:
            src: Source string to tokenise.

        Yields:
            Tokens in source order, including any emitted by an end-of-input rule.

        Raises:
            LexingError: If no rule matches or a handler selects an unknown mode.
        """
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
