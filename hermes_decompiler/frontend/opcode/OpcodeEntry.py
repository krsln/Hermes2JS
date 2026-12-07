import json
import re
import ast
from dataclasses import dataclass
from typing import Any

from hermes_decompiler.core.logging.Setup import get_logger

logger = get_logger(__name__)

# ==> 00000394: <Jmp>: <Addr8: 18>  # Address: 000003a6
_TARGET_ADDRESS_RE = re.compile(r"Address:\s*([0-9A-Fa-f]+)")

# ==> 00000010: <CreateGeneratorClosure>: <Reg8: 1, Reg8: 0, function_id: 11946>  # Function: [#11946  of 9 bytes]: 3 params @ offset 0x002b9c07
_FUNCTION_RE = re.compile(
    r'Function:\s*\[#(\d+)\s+"?([^"]*)"?\s+of\s+(\d+)\s+bytes]'
    r'(?:\s*:\s*(\d+)\s+params)?'
    r'(?:\s*@\s*offset\s*(0x[0-9A-Fa-f]+))?'
)

# ==> 00000009: <GetByIdShort>: <Reg8: 2, Reg8: 3, UInt8: 1, string_id: 86> # String: 'apply' (Identifier)
# Quoting switches to double quotes whenever the literal itself
# contains an unescaped single quote (see e.g. `String: "'" (String)`
# for the one-character string "'"), so both delimiters must be
# accepted - a single-quote-only pattern silently fails to match
# whenever a string/identifier contains an apostrophe.
_IDENTIFIER_RE = re.compile(
    r"String:\s*(?:'([^']*)'|\"([^\"]*)\")\s*\(Identifier\)"
)

# ==> 00000196: <LoadConstString>: <Reg8: 11, string_id: 4> # String: 'Generator functions may not be called on executing generators' (String)
_STRING_RE = re.compile(
    r"String:\s*(?:'([^']*)'|\"([^\"]*)\")\s*\(String\)"
)

# ==> 0000007d: <CreateRegExp>: <Reg8: 2, string_id: 7509, string_id: 11399, UInt32: 199>  # String: '\\(eval code' (String)  # String: 'g' (Identifier)
_REGEX_STRINGS_RE = re.compile(r"String:\s*(?:'([^']*)'|\"([^\"]*)\")")

# ==> 000001a8: <NewArrayWithBuffer>: <Reg8: 14, UInt16: 5, UInt16: 5, UInt16: 46337>  # Array: ['hsl', 'hsv', 'hsl', 'hwb', 'hcg']
_ARRAY_RE = re.compile(r"Array:\s*(\[.*])")

# ==> 00000008: <SwitchImm>: <Reg8: 1, UInt32: 193, Addr32: 187, UInt32: 0, UInt32: 27>  # Address: 000000c3  # Jump table: [0000004c, 0000001a, 0000004c, 000000c3, 000000c3, 000000aa, 000000c3, 000000c3, 000000c3, 000000c3, 000000c3, 00000030, 000000c3, 0000007a, 000000c3, 0000004c, 00000092, 000000c3, 000000c3, 00000062, 000000c3, 000000c3, 000000c3, 000000c3, 000000c3, 000000c3, 000000aa, 000000aa]
_JUMP_TABLE_RE = re.compile(r"Jump table:\s*\[([^]]*)]")
_STRING_SWITCH_RE = re.compile(r"String switch table:\s*(?=\[)")

# ==> 0000000f: <CallBuiltin>: <Reg8: 5, UInt8: 47, UInt8: 2>  # Built-in function: [#47 apply]
_BUILTIN_RE = re.compile(r"Built-in function:\s*\[#(\d+)\s+([^]]+)]")

# ==> 00000016: <NewObjectWithBuffer>: <Reg8: 1, UInt16: 3, UInt16: 2, UInt16: 12803, UInt16: 23466>  # Object: {'name': 'Ada', 'age': 30}
# Only the marker + opening brace are matched here; the closing brace is
# found via `_extract_balanced_braces` (below) since a naive `{.*}` regex
# would break on nested objects/arrays or on `{`/`}` appearing inside a
# string value (e.g. Reanimated/worklet 'code' fields).
_OBJECT_RE = re.compile(r"Object:\s*(\{)")


class _JSUndefinedType:
    """
    Sentinel for a JS `undefined` value recovered from an `Object:`/
    `Array:` bytecode comment - distinct from Python `None` (which is
    what a JS `null` in the same comment normalizes to).

    `_parse_array_literal`/`_parse_object_literal` used to normalize
    both `null` and `undefined` in the comment text to `None` before
    `ast.literal_eval`, so a `NewObjectWithBuffer`/`NewArrayWithBuffer`
    literal containing `undefined` was silently reproduced as `null`
    in the decompiled JS - an observable behavior change (e.g.
    `{value: undefined, done: true}` from a generator's own iterator
    result becoming `{value: null, done: true}`), since `python_literal`
    has no way to tell "really null" apart from "was undefined" once
    both have collapsed to the same Python `None`. Consumers of
    `array_literal`/`object_literal` (`NewArrayWithBuffer`,
    `NewObjectWithBuffer`) check for this sentinel and emit
    `UndefinedLiteral()` instead of routing it through `python_literal`.
    """
    __slots__ = ()

    def __repr__(self) -> str:
        return "undefined"


JS_UNDEFINED = _JSUndefinedType()

# Placed into the comment text (quoted, so it round-trips through
# `ast.literal_eval` as an ordinary string) wherever the original text
# had a bare `undefined` token; replaced with `JS_UNDEFINED` after
# parsing. Control characters make an accidental collision with a
# genuine string value in real bytecode data effectively impossible.
_UNDEFINED_MARKER = "\x01__hermes_decompiler_js_undefined__\x01"


def _restore_undefined_markers(value) -> Any:
    """Recursively replace `_UNDEFINED_MARKER` strings (however deeply
    nested in a parsed array/object literal) with `JS_UNDEFINED`."""
    if value == _UNDEFINED_MARKER:
        return JS_UNDEFINED
    if isinstance(value, dict):
        return {k: _restore_undefined_markers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_restore_undefined_markers(v) for v in value]
    return value


# JS keyword -> what `ast.literal_eval` should see instead. `undefined` gets
# the marker (see `_UNDEFINED_MARKER`) so it stays distinct from `null`.
_JS_KEYWORDS = {
    "null": "None",
    "true": "True",
    "false": "False",
    "undefined": f'"{_UNDEFINED_MARKER}"',
}

_BARE_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")


def _normalize_js_literals(text: str) -> str:
    """Rewrites JS `null`/`true`/`false`/`undefined` to what
    `ast.literal_eval` understands - but ONLY outside string literals.

    The comment text is a Python-repr-like literal whose string values can
    themselves be JavaScript source (a Reanimated worklet's `code` field:
    `{'code': "function f(m){if(m[6]!==undefined){return null;}}"}`). A
    plain `re.sub(r"\bnull\b", ...)` over the whole text:

    - corrupts such a value silently (`return null;` -> `return None;`,
      `true` -> `True`), and
    - for `undefined` splices a quoted marker into the middle of an
      already-quoted string, which breaks the quoting and makes the whole
      literal unparseable (`SyntaxError`) - the NewObjectWithBuffer
      "No valid object parsed from comment" failures.

    So walk the text, copy string literals through untouched (honouring
    `\\`-escapes, so an escaped quote doesn't end the string), and replace
    only bare words.
    """
    out: list[str] = []
    i, n = 0, len(text)

    while i < n:
        ch = text[i]

        if ch in "'\"":
            j = i + 1

            while j < n and text[j] != ch:
                j += 2 if text[j] == "\\" else 1

            out.append(text[i:j + 1])
            i = j + 1
        elif ch.isalpha() or ch in "_$":
            match = _BARE_WORD_RE.match(text, i)
            assert match is not None  # `ch` is a letter, `_` or `$`: the word pattern starts with exactly that
            word = match.group(0)
            out.append(_JS_KEYWORDS.get(word, word))
            i += len(word)
        else:
            out.append(ch)
            i += 1

    return "".join(out)


@dataclass(slots=True)
class FunctionReference:
    id: int
    name: str
    byte_size: int
    param_count: int | None = None
    offset: str | None = None


@dataclass(slots=True)
class BuiltinFunctionReference:
    id: int
    name: str


class OpcodeEntry:
    """Represents a single opcode entry in Hermes bytecode, including its bytecode, address, and metadata."""
    bytecode: str
    comment: str = ""
    offset: str = ""
    address: int = 0  # instruction offset
    opcode: str = ""
    args: str = ""

    index: int | None = None

    target_address: int | None = None
    jump_table: tuple[int, ...] | None = None
    string_switch_table: tuple[tuple[str, int], ...] | None = None

    identifier_name: str | None = None
    string_literal: str | None = None
    array_literal: list | None = None
    object_literal: dict | None = None
    function: FunctionReference | None = None
    builtin_function: BuiltinFunctionReference | None = None

    def __init__(self, bytecode: str, hex_address: str, comment: str = "", opcode: str = "", args: str = "") -> None:
        self.bytecode = bytecode
        self.offset = hex_address
        self.address = self._safe_parse_address(hex_address)
        self.comment = comment
        self.opcode = opcode
        self.args = args
        self._parse_comment()

    def _parse_comment(self) -> None:

        if not self.comment:
            return

        if match := _TARGET_ADDRESS_RE.search(self.comment):
            self.target_address = int(match.group(1), 16)

        # `.finditer` (not `.search`): a comment CAN carry more than one
        # `String: '...' (Identifier)` / `String: '...' (String)`. Using
        # `.search` here would silently keep only the first and drop the
        # rest with no trace. There is currently no opcode whose handler
        # needs more than the first match (`CreateRegExp`, the one case
        # that genuinely carries two strings - pattern and flags - already
        # has its own dedicated `_REGEX_STRINGS_RE` extraction below, so
        # this isn't exposing a second unused field "for later"), but if a
        # comment ever does carry more than one, that's worth knowing
        # about rather than losing silently.
        identifier_matches = [
            m.group(1) if m.group(1) is not None else m.group(2)
            for m in _IDENTIFIER_RE.finditer(self.comment)
        ]
        if identifier_matches:
            self.identifier_name = identifier_matches[0]
            if len(identifier_matches) > 1:
                logger.debug(
                    "Comment has %d Identifier strings, only the first is "
                    "used (identifier_name=%r): %r",
                    len(identifier_matches), self.identifier_name, self.comment,
                )

        string_matches = [
            m.group(1) if m.group(1) is not None else m.group(2)
            for m in _STRING_RE.finditer(self.comment)
        ]
        if string_matches:
            self.string_literal = string_matches[0]
            if len(string_matches) > 1:
                logger.debug(
                    "Comment has %d String literals, only the first is "
                    "used (string_literal=%r): %r",
                    len(string_matches), self.string_literal, self.comment,
                )

        if match := _ARRAY_RE.search(self.comment):
            try:
                self.array_literal = self._parse_array_literal(match.group(1))
            except (SyntaxError, ValueError):
                logger.warning("Invalid array literal: %r", self.comment)

        if match := _OBJECT_RE.search(self.comment):
            obj_str = self._extract_balanced_braces(self.comment, match.start(1))
            if obj_str is None:
                logger.warning("Unbalanced object literal braces: %r", self.comment)
            else:
                try:
                    self.object_literal = self._parse_object_literal(obj_str)
                except (SyntaxError, ValueError, TypeError):
                    logger.warning("Invalid object literal: %r", self.comment)

        if match := _FUNCTION_RE.search(self.comment):
            self.function = FunctionReference(
                id=int(match.group(1)),
                name=match.group(2),
                byte_size=int(match.group(3)),
                param_count=int(match.group(4)) if match.group(4) else None,
                offset=match.group(5),
            )

        if match := _BUILTIN_RE.search(self.comment):
            self.builtin_function = BuiltinFunctionReference(id=int(match.group(1)), name=match.group(2))

        if match := _STRING_SWITCH_RE.search(self.comment):
            # `[["case", "0000007a"], ...]` (JSON: a case string may hold `]`, `#`, quotes)
            try:
                pairs, _ = json.JSONDecoder().raw_decode(self.comment, match.end())
                self.string_switch_table = tuple((str(text), int(target, 16)) for text, target in pairs)
            except (ValueError, TypeError):
                logger.warning("Invalid string switch table in %r", self.comment[:80])

        if match := _JUMP_TABLE_RE.search(self.comment):
            entries = []

            for value in match.group(1).split(","):
                value = value.strip()
                if not value:
                    continue

                try:
                    entries.append(int(value, 16))
                except ValueError:
                    logger.warning("Invalid jump table entry %r", value)

            self.jump_table = tuple(entries)

    @classmethod
    def _parse_array_literal(cls, text: str) -> Any:
        # `undefined` is kept distinct from `null`/`None` (see
        # `JS_UNDEFINED`'s own docstring) rather than collapsed to `None`;
        # string contents are never touched (see `_normalize_js_literals`).
        text = _normalize_js_literals(text)

        return _restore_undefined_markers(ast.literal_eval(text))

    @classmethod
    def _parse_object_literal(cls, text: str) -> dict:
        """
        Parse the balanced `{...}` substring captured for an `Object:`
        comment into a plain dict, normalizing JS-style `true`/`false`/
        `null` to their Python equivalents first (same convention as
        `_parse_array_literal`).
        """
        # `undefined` is kept distinct from `null`/`None` (see
        # `JS_UNDEFINED`'s own docstring) rather than collapsed to `None`;
        # string contents are never touched (see `_normalize_js_literals`).
        text = _normalize_js_literals(text)

        parsed = ast.literal_eval(text)
        if not isinstance(parsed, dict):
            raise ValueError(f"Expected a dict literal, got {type(parsed).__name__}: {text!r}")

        return _restore_undefined_markers(parsed)

    @staticmethod
    def _extract_balanced_braces(text: str, start: int) -> str | None:
        """
        `text[start]` is assumed to be '{'. Returns the substring up to
        the matching closing '}', ignoring braces that appear inside
        string literals (so `{`/`}` in a string value, e.g. a worklet's
        stringified 'code' field, doesn't throw off the brace count).
        """
        if start >= len(text) or text[start] != "{":
            return None

        depth = 0
        i = start
        in_string = False
        string_char = None
        escape = False

        while i < len(text):
            ch = text[i]

            if in_string:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == string_char:
                    in_string = False
                    string_char = None
            else:
                if ch in ("'", '"'):
                    in_string = True
                    string_char = ch
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        return text[start: i + 1]

            i += 1

        return None

    def resolve_pattern_and_flags(self) -> tuple[str | None, str | None]:
        # `finditer` (unlike `findall`) leaves a non-participating
        # alternation group as None rather than '', so an empty-but-real
        # match (e.g., flags == '') can be told apart from "the other
        # delimiter matched instead".
        matches = [
            m.group(1) if m.group(1) is not None else m.group(2)
            for m in _REGEX_STRINGS_RE.finditer(self.comment)
        ]

        if len(matches) >= 2:
            return matches[0], matches[1]

        return None, None

    @staticmethod
    def _safe_parse_address(hex_address: str) -> int:
        """
        Safely convert a hexadecimal address string to an integer.

        Returns 0 if the input is empty or invalid.
        """

        if not hex_address:
            return 0
        try:
            return int(hex_address, 16)
        except ValueError:
            logger.warning("Invalid hex address %r, defaulting to 0", hex_address)
            return 0

    def __str__(self) -> str:
        return (f"OpcodeEntry(bytecode='{self.bytecode}', offset={self.offset}, address={self.address}, "
                f"opcode='{self.opcode}', args='{self.args}', comment='{self.comment}')")

    def to_dict(self) -> dict[str, Any]:
        """Converts the OpcodeEntry object to a dictionary for JSON serialization."""
        return {
            "bytecode": self.bytecode,
            "offset": self.offset,
            "address": self.address,
            "comment": self.comment,
            "opcode": self.opcode,
            "args": self.args
        }
