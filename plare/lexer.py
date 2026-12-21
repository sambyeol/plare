"""Tokenise source text with ordered regular expressions and named modes.

Use Lexer.lex() for a token generator or Lexer.start() for a LexBuffer
whose mode and position can be changed between matches.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Generator, Iterator

from plare.exception import LexingError, PlareRuntimeError
from plare.token import Token
from plare.utils import logger

type LexerHandler[T] = (
    Callable[[str, T, int, int], Token | str | list[Token]] | type[Token] | str
)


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
        patterns: dict[str, list[tuple[str, LexerHandler[T]]]],
        state_factory: Callable[[], T] = lambda: None,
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

    def lex(self, var: str, src: str) -> Generator[Token, None, None]:
        """Generate tokens from ``src`` starting in mode ``var``.

        The first read creates the user state and starts matching. Use
        ``start()`` to control the mode between matches.

        Raises:
            KeyError: If the current mode is unknown.
            LexingError: If no rule matches the next character.
        """
        buf = LexBuffer(self, var, src)
        # Yield matches directly so Python handles send() and generator errors.
        while buf.src is not None:
            # A caller can replace the lexer's rules between reads.
            buf.patterns = self.patterns
            if buf.mode not in buf.patterns:
                raise KeyError(buf.mode)
            result = buf.match_rule()
            if isinstance(result, Token):
                yield result
            elif isinstance(result, list):
                yield from result

    def start(self, var: str, src: str) -> LexBuffer[T]:
        """Start tokenising the given source string one token at a time.

        Each call creates the user state immediately. Matching starts when
        the caller requests the first token.

        Args:
            var: Name of the initial lexer mode.
            src: Source string to tokenise.

        Returns:
            A new LexBuffer that reads tokens on demand.
        """
        return LexBuffer(self, var, src)


class LexBuffer[T](Iterator[Token]):
    """A single-pass token iterator for one input.

    The buffer checks the current mode before each match. If a handler
    emitted several tokens, the buffer returns all of them before that match.

    Attributes:
        patterns: Compiled rules shared with the lexer.
        src: Remaining text. An empty string allows one final match at EOF.
            None means matching has ended, though pending tokens may remain.
        mode: Name of the mode used for the next match.
        lineno: One-based line number of the next character to match.
        offset: Zero-based column of the next character to match.
        state: User state passed to handlers for this input.
        pending: Tokens still to return from the last match.
        running: Whether the buffer is currently reading a token.

    Example:
        >>> lexer = Lexer({
        ...     "word": [(r"[a-z]+", Token)],
        ...     "number": [(r"[0-9]+", Token)],
        ... })
        >>> buf = lexer.start("word", "abc42")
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
        """
        self.patterns = lexer.patterns
        self.src: str | None = src
        self.mode = var
        self.lineno: int = 1
        self.offset: int = 0
        self.state: T = lexer.state_factory()
        self.pending: Iterator[Token] = iter(())
        self.running = False

    def __next__(self) -> Token:
        """Read one token from the input.

        Returns:
            The next token in source order.

        Raises:
            StopIteration: If no tokens remain.
            LexingError: If the current mode is unknown or no rule matches.
            PlareRuntimeError: If the buffer is already processing a match
                or a callback raises StopIteration.
        """
        if self.running:
            raise PlareRuntimeError("LexBuffer is already executing")

        self.running = True
        try:
            while True:
                # One match can produce several tokens. Return them one at a time.
                token = next(self.pending, None)
                if token is not None:
                    return token

                if self.src is None:
                    break

                result = self.match_rule()
                if isinstance(result, Token):
                    return result
                if isinstance(result, list):
                    self.pending = iter(result)
        except BaseException as error:
            self.src = None
            self.pending = iter(())
            if isinstance(error, StopIteration):
                raise PlareRuntimeError(
                    "Lexer callback raised StopIteration"
                ) from error
            raise
        finally:
            self.running = False
        raise StopIteration

    def match_rule(self) -> Token | list[Token] | None:
        """Consume one match in the current mode and advance the input position.

        Only iteration drains pending tokens from previous matches.

        Returns:
            The token or list of tokens from this match, or None for a mode
            change or the end of input.

        Raises:
            LexingError: If the current mode is unknown or no rule matches.
        """
        src = self.src
        if src is None:
            return None

        patterns = self.patterns.get(self.mode)
        if patterns is None:
            raise LexingError(
                f"Unknown lexer mode {self.mode!r}", self.lineno, self.offset
            )

        for regex, handler in patterns:
            match = regex.match(src)
            if match is not None:
                break
        else:
            if len(src) == 0:
                # Reaching EOF without a matching rule ends iteration normally.
                self.src = None
                return None

            raise LexingError(
                f"Unexpected character: {src[0]}", self.lineno, self.offset
            )

        matched = match.group(0)
        logger.debug(
            "Pattern matched: %s (from %s), %s", regex, self.mode, repr(matched)
        )
        # Keep "" for one final match at EOF, then set src to None.
        self.src = src[len(matched) :] if len(src) > 0 else None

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
        if isinstance(result, (Token, list)):
            return result
        self.mode = result
        return None
