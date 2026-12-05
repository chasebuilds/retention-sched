"""Retention expression parser.

Grammar (case-insensitive, whitespace between tokens is optional where unambiguous)::

    expression := "permanent" | "permanently"
                | duration "after" trigger
                | "until" event [ "+" duration ]
    duration   := term { ["+"] term }
    term       := INTEGER unit
    unit       := y | yr | yrs | year | years          (calendar years)
                | m | mo | mos | month | months        (calendar months, never minutes)
                | w | wk | wks | week | weeks          (7 days)
                | d | day | days
    trigger    := "created" | event
    event      := "event" ":" NAME | "superseded"      ("superseded" is short for event:superseded)
    NAME       := letters, digits and underscores, starting with a letter or underscore

Examples: ``7y after event:contract_end``, ``3y after created``, ``permanent``,
``until superseded + 1y``, ``1y6m after created``, ``90d after event:termination``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .dates import Duration

# unit word -> (field, multiplier)
UNITS: dict[str, tuple[str, int]] = {}
for _words, _field, _mult in (
    (("y", "yr", "yrs", "year", "years"), "years", 1),
    (("m", "mo", "mos", "month", "months"), "months", 1),
    (("w", "wk", "wks", "week", "weeks"), "days", 7),
    (("d", "day", "days"), "days", 1),
):
    for _w in _words:
        UNITS[_w] = (_field, _mult)

_TOKEN = re.compile(r"\s*(?:(?P<int>\d+)|(?P<word>[A-Za-z_]+)|(?P<sym>[:+]))")
_NAME = re.compile(r"[a-z_][a-z0-9_]*")


class RetentionSyntaxError(ValueError):
    """A retention expression that does not match the grammar. ``pos`` is a 0-based column."""

    def __init__(self, message: str, text: str, pos: int):
        super().__init__(message)
        self.message = message
        self.text = text
        self.pos = pos

    def __str__(self) -> str:
        return f"{self.message}\n    {self.text}\n    {' ' * self.pos}^"

    def one_line(self) -> str:
        return f"{self.message} (at column {self.pos + 1} of {self.text!r})"


@dataclass(frozen=True)
class Rule:
    permanent: bool
    duration: Duration
    trigger: str | None  # "created", an event name, or None when permanent
    text: str

    @property
    def event(self) -> str | None:
        return None if self.permanent or self.trigger == "created" else self.trigger

    def canonical(self) -> str:
        if self.permanent:
            return "permanent"
        trig = "created" if self.trigger == "created" else f"event:{self.trigger}"
        return f"{self.duration} after {trig}"


@dataclass
class _Tok:
    kind: str
    value: str
    pos: int
    end: int


def _tokenize(text: str) -> list[_Tok]:
    toks: list[_Tok] = []
    i = 0
    while i < len(text):
        if text[i:].strip() == "":
            break
        m = _TOKEN.match(text, i)
        if not m:
            bad = i + (len(text[i:]) - len(text[i:].lstrip()))
            raise RetentionSyntaxError(f"unexpected character {text[bad]!r}", text, bad)
        kind = m.lastgroup or "sym"
        start = m.start(kind)
        toks.append(_Tok(kind, m.group(kind).lower(), start, m.end()))
        i = m.end()
    return toks


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.toks = _tokenize(text)
        self.i = 0

    def peek(self) -> _Tok | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self) -> _Tok | None:
        tok = self.peek()
        self.i += tok is not None
        return tok

    def err(self, message: str, tok: _Tok | None = None) -> RetentionSyntaxError:
        pos = tok.pos if tok else len(self.text.rstrip())
        return RetentionSyntaxError(message, self.text, pos)

    def is_word(self, *words: str) -> bool:
        tok = self.peek()
        return tok is not None and tok.kind == "word" and tok.value in words

    def expect_end(self) -> None:
        tok = self.peek()
        if tok is not None:
            raise self.err(f"unexpected {tok.value!r} after a complete expression", tok)

    def duration(self) -> Duration:
        fields = {"years": 0, "months": 0, "days": 0}
        first = True
        while True:
            tok = self.peek()
            if tok is None or tok.kind != "int":
                if first:
                    raise self.err("expected a number such as '7' in '7y'", tok)
                break
            self.next()
            unit = self.next()
            if unit is None:
                raise self.err(f"expected a unit (y, m, w or d) after {tok.value!r}")
            if unit.kind != "word" or unit.value not in UNITS:
                raise self.err(
                    f"unknown unit {unit.value!r}; use y (years), m (months), w (weeks) or d (days)", unit
                )
            field, mult = UNITS[unit.value]
            fields[field] += int(tok.value) * mult
            first = False
            nxt = self.peek()
            after = self.toks[self.i + 1] if self.i + 1 < len(self.toks) else None
            if nxt is not None and nxt.kind == "sym" and nxt.value == "+" and after and after.kind == "int":
                self.next()
        return Duration(**fields)

    def name(self) -> str:
        tok = self.next()
        if tok is None or tok.kind not in ("word", "int"):
            raise self.err("expected an event name after 'event:'", tok)
        parts, end = [tok.value], tok.end
        while (nxt := self.peek()) is not None and nxt.kind in ("word", "int") and nxt.pos == end:
            parts.append(nxt.value)
            end = nxt.end
            self.next()
        value = "".join(parts)
        if not _NAME.fullmatch(value):
            raise self.err(f"event name {value!r} must start with a letter or underscore", tok)
        return value

    def event(self, context: str) -> str:
        tok = self.peek()
        if self.is_word("superseded"):
            self.next()
            return "superseded"
        if self.is_word("event"):
            self.next()
            colon = self.next()
            if colon is None or colon.value != ":":
                raise self.err("expected ':' after 'event' (write event:NAME)", colon)
            return self.name()
        if tok is None:
            raise self.err(f"expected {context}")
        if tok.kind == "word":
            raise self.err(f"unknown trigger {tok.value!r}; write 'event:{tok.value}' or 'created'", tok)
        raise self.err(f"expected {context}, got {tok.value!r}", tok)

    def parse(self) -> Rule:
        if not self.toks:
            raise RetentionSyntaxError("empty retention expression", self.text, 0)
        if self.is_word("permanent", "permanently"):
            self.next()
            self.expect_end()
            return Rule(True, Duration(), None, self.text)
        if self.is_word("until"):
            self.next()
            trig = self.event("an event after 'until', e.g. 'until superseded'")
            dur = Duration()
            tok = self.peek()
            if tok is not None and tok.value == "+":
                self.next()
                dur = self.duration()
            self.expect_end()
            return Rule(False, dur, trig, self.text)
        tok = self.peek()
        if tok is not None and tok.kind == "int":
            dur = self.duration()
            if not self.is_word("after"):
                nxt = self.peek()
                if nxt is None:
                    raise self.err("missing trigger: add 'after created' or 'after event:NAME'")
                raise self.err(f"expected 'after' following the duration, got {nxt.value!r}", nxt)
            self.next()
            if self.is_word("created"):
                self.next()
                trig = "created"
            else:
                trig = self.event("'created' or 'event:NAME' after 'after'")
            self.expect_end()
            return Rule(False, dur, trig, self.text)
        raise self.err("expected 'permanent', 'until ...' or a duration like '7y after created'", tok)


def parse_retention(text: str | None) -> Rule:
    """Parse one retention expression. Raises RetentionSyntaxError with a column pointer."""
    return _Parser("" if text is None else str(text)).parse()
