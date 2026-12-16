#!/usr/bin/env python3
"""bistroc - Minimal zero-dependency compiler for BISTRO v1 (.bistro) schemas."""

from __future__ import annotations

import argparse
import dataclasses
import fractions
import importlib
import math
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Literal, Union

# ---------------------------------------------------------------------------
# AST & Compiled IR
# ---------------------------------------------------------------------------

PRIMITIVE_FIXED_RE = re.compile(r"^(ubits|sbits)(0|[1-9]\d*)$")
PRIMITIVE_FIXED_LEADZERO_RE = re.compile(r"^(ubits|sbits)0\d+$")
QNORM_RE = re.compile(r"^qnorm(0|[1-9]\d*)$")
QNORM_LEADZERO_RE = re.compile(r"^qnorm0\d+$")
VARINT_BYTES: dict[str, int] = {
    "uint16": 2, "int16": 2,
    "uint32": 4, "int32": 4,
    "uint64": 8, "int64": 8,
}
LEB128_MAX_CHUNKS: dict[str, int] = {
    "uint16": 3, "int16": 3,
    "uint32": 5, "int32": 5,
    "uint64": 9, "int64": 9,
}
LEB128_MAX_BITS: dict[str, int] = {
    "uint16": 18, "int16": 18,
    "uint32": 36, "int32": 36,
    "uint64": 72, "int64": 72,
}
FLOAT_BITS: dict[str, int] = {"float16": 16, "float": 32, "double": 64}
RESERVED_BASES = {
    "bool", "uint8", "int8", "bytes", "string", "int", "fixed",
    *VARINT_BYTES, *FLOAT_BITS,
}
KEYWORDS = {
    "syntax", "package", "import", "const", "enum", "flags",
    "struct", "message", "union", "optional", "sparse", "clamped",
    "reserved", "align", "bit", "byte",
}
VALID_ALIGNMENTS = {2, 4, 8, 16, 32, 64}


@dataclasses.dataclass(frozen=True)
class SourceLoc:
    file: Path
    line: int
    col: int

    def __str__(self) -> str:
        return f"{self.file}:{self.line}:{self.col}"


class BistroError(Exception):
    def __init__(self, message: str, loc: SourceLoc | None = None) -> None:
        self.loc = loc
        super().__init__(f"{loc}: {message}" if loc else message)


@dataclasses.dataclass
class ConstDecl:
    name: str
    fqn: str
    package: str
    value: int
    loc: SourceLoc
    doc: str = ""


@dataclasses.dataclass
class TypeRef:
    base: str
    array_kind: Literal["none", "fixed", "bounded"] = "none"
    array_size: int | None = None
    optional: bool = False
    elem_optional: bool = False
    sparse: bool = False
    clamped: bool = False
    parenthesized_elem: bool = False
    loc: SourceLoc | None = None
    resolved: Decl | None = None  # populated during semantic pass for named types
    array_bound_ref: str | None = None
    array_bound_loc: SourceLoc | None = None

    # int<min, max>
    range_min: int | None = None
    range_max: int | None = None
    range_min_ref: str | None = None
    range_max_ref: str | None = None
    range_min_loc: SourceLoc | None = None
    range_max_loc: SourceLoc | None = None
    range_width: int = 0
    range_signed: bool = False

    # qnormW<min, max>
    qnorm_width: int = 0
    qnorm_min: float = 0.0
    qnorm_max: float = 0.0
    qnorm_min_bits: int = 0
    qnorm_max_bits: int = 0
    qnorm_symmetric: bool = False
    qnorm_exact_zero: bool = False
    qnorm_q_zero: int = 0

    # fixed<min, max, step>
    fixed_min_dec: str = ""
    fixed_max_dec: str = ""
    fixed_step_dec: str = ""
    fixed_min: float = 0.0
    fixed_max: float = 0.0
    fixed_step: float = 0.0
    fixed_steps: int = 0
    fixed_width: int = 0
    fixed_exact_zero: bool = False
    fixed_q_zero: int = 0

    @property
    def is_primitive(self) -> bool:
        return self.resolved is None

    def length_bits(self, masked: bool = False) -> int:
        if self.array_kind != "bounded":
            return 0
        assert self.array_size is not None
        return ceil_log2(self.array_size) if masked else ceil_log2(self.array_size + 1)


@dataclasses.dataclass
class EnumItem:
    name: str
    value: int
    loc: SourceLoc
    doc: str = ""


@dataclasses.dataclass
class EnumDecl:
    name: str
    fqn: str
    package: str
    base_type: str  # normalized: ubits1..64, sbits2..64, uint16/32/64, int16/32/64
    width: int
    items: list[EnumItem]
    loc: SourceLoc
    schema_hash: int = 0
    doc: str = ""
    end_line: int = 0

    @property
    def is_signed(self) -> bool:
        return self.base_type.startswith("sbits") or self.base_type.startswith("int")

    @property
    def is_varint(self) -> bool:
        return self.base_type in VARINT_BYTES

    @property
    def max_bits(self) -> int:
        if self.base_type in LEB128_MAX_BITS:
            return LEB128_MAX_BITS[self.base_type]
        return self.width

    @property
    def value_range(self) -> tuple[int, int]:
        if self.is_signed:
            half = 1 << (self.width - 1)
            return (-half, half - 1)
        return (0, (1 << self.width) - 1)

    @property
    def canonical_type_sig(self) -> str:
        if self.base_type in VARINT_BYTES:
            return f"v{'u' if self.base_type.startswith('u') else 's'}{self.width}"
        return f"{'s' if self.is_signed else 'u'}{self.width}"

    @property
    def has_zero(self) -> bool:
        return any(it.value == 0 for it in self.items)


@dataclasses.dataclass
class FlagsItem:
    name: str
    bit: int
    loc: SourceLoc
    doc: str = ""


@dataclasses.dataclass
class FlagsDecl:
    name: str
    fqn: str
    package: str
    base_type: str  # normalized: ubits1..64
    width: int
    items: list[FlagsItem]
    loc: SourceLoc
    valid_mask: int = 0
    schema_hash: int = 0
    doc: str = ""
    end_line: int = 0

    @property
    def max_bits(self) -> int:
        return self.width

    @property
    def canonical_type_sig(self) -> str:
        return f"u{self.width}"


@dataclasses.dataclass
class Field:
    name: str
    type: TypeRef | None
    loc: SourceLoc
    kind: Literal["field", "reserved", "align", "bit", "byte"] = "field"
    reserved_bits: int = 0
    align_bits: int = 0
    const_items: list[tuple[int | None, str | None, SourceLoc]] = dataclasses.field(default_factory=list)
    const_values: list[int] = dataclasses.field(default_factory=list)
    const_bits: int = 0
    const_nonzero: bool = False
    maskable: bool = False
    mask_index: int | None = None
    zero_bits: int = 0
    doc: str = ""
    start_line: int = 0

    @property
    def masked_nonzero_savings(self) -> int:
        if (
            self.kind == "field"
            and self.type is not None
            and self.maskable
            and self.type.array_kind == "bounded"
            and self.type.array_size is not None
            and (self.type.array_size & (self.type.array_size - 1)) == 0
        ):
            return 1
        return 0


@dataclasses.dataclass
class StructDecl:
    name: str
    fqn: str
    package: str
    fields: list[Field]
    loc: SourceLoc
    max_bits: int = 0
    zero_bits: int = 0
    can_be_zero: bool = True
    has_align: bool = False
    schema_hash: int = 0
    max_delta_mod64: tuple[int, ...] = ()
    zero_delta_mod64: tuple[int, ...] = ()
    doc: str = ""
    end_line: int = 0

    @property
    def named_fields(self) -> list[Field]:
        return [f for f in self.fields if f.kind == "field"]


@dataclasses.dataclass
class MessageDecl:
    name: str
    fqn: str
    package: str
    fields: list[Field]
    loc: SourceLoc
    max_bits: int = 0
    zero_bits: int = 0
    mask_bits: int = 0
    can_be_zero: bool = True
    has_align: bool = False
    schema_hash: int = 0
    max_delta_mod64: tuple[int, ...] = ()
    zero_delta_mod64: tuple[int, ...] = ()
    doc: str = ""
    end_line: int = 0

    @property
    def named_fields(self) -> list[Field]:
        return [f for f in self.fields if f.kind == "field"]


@dataclasses.dataclass
class UnionVariant:
    name: str
    type: TypeRef | None  # None for unit variant
    loc: SourceLoc
    doc: str = ""
    start_line: int = 0


@dataclasses.dataclass
class UnionDecl:
    name: str
    fqn: str
    package: str
    variants: list[UnionVariant]
    loc: SourceLoc
    tag_bits: int = 0
    max_bits: int = 0
    has_align: bool = False
    schema_hash: int = 0
    max_delta_mod64: tuple[int, ...] = ()
    doc: str = ""
    end_line: int = 0


Decl = Union[EnumDecl, FlagsDecl, StructDecl, MessageDecl, UnionDecl]


@dataclasses.dataclass
class SchemaFile:
    path: Path
    package: str
    imports: list[tuple[str, SourceLoc]]
    decls: list[Decl]
    consts: list[ConstDecl] = dataclasses.field(default_factory=list)
    resolved_imports: list[Path] = dataclasses.field(default_factory=list)
    package_loc: SourceLoc | None = None
    rel_path: Path | None = None
    doc: str = ""


@dataclasses.dataclass
class CompiledUnit:
    root: SchemaFile
    files: dict[Path, SchemaFile]
    types: dict[str, Decl]
    topo_order: list[Decl]
    schema_hash: int
    canonical_desc: str
    consts: dict[str, ConstDecl] = dataclasses.field(default_factory=dict)
    reachable: dict[str, dict[str, Decl]] = dataclasses.field(default_factory=dict)
    warnings: list[str] = dataclasses.field(default_factory=list)


# ---------------------------------------------------------------------------
# Bit-Width & Helper Utilities (also shared by generators)
# ---------------------------------------------------------------------------

def ceil_log2(n: int) -> int:
    return (n - 1).bit_length() if n > 1 else 0


def parse_fixed_prim(base: str) -> tuple[str, int] | None:
    m = PRIMITIVE_FIXED_RE.match(base)
    return (m.group(1), int(m.group(2))) if m else None


def parse_qnorm_prim(base: str) -> int | None:
    m = QNORM_RE.match(base)
    return int(m.group(1)) if m else None


def is_builtin_base(base: str) -> bool:
    return (
        base in RESERVED_BASES
        or parse_fixed_prim(base) is not None
        or parse_qnorm_prim(base) is not None
    )


def f32_round(val: float) -> float:
    if not math.isfinite(val):
        return val
    try:
        r = struct.unpack("<f", struct.pack("<f", val))[0]
    except OverflowError:
        return float("-inf") if val < 0.0 else float("inf")
    return 0.0 if r == 0.0 else r


def f32_bits_canon(val: float) -> int:
    if val == 0.0:
        return 0
    return struct.unpack("<I", struct.pack("<f", val))[0]


@dataclasses.dataclass(frozen=True)
class ExactDecimal:
    frac: fractions.Fraction
    canon: str
    f64: float


def parse_exact_decimal(neg: bool, raw: str, loc: SourceLoc) -> ExactDecimal:
    if "e" in raw or "E" in raw:
        mant_str, exp_str = re.split(r"[eE]", raw, maxsplit=1)
        exp = int(exp_str)
    else:
        mant_str, exp = raw, 0
    if "." in mant_str:
        ip, fp = mant_str.split(".", 1)
    else:
        ip, fp = mant_str, ""
    if len(ip) > 1 and ip.startswith("0"):
        raise BistroError(f"Leading zeros are not allowed in decimal literal {raw!r}", loc)
    scale = exp - len(fp)
    digits = (ip + fp).lstrip("0")
    if not digits:
        return ExactDecimal(fractions.Fraction(0), "0", 0.0)
    if abs(scale) > 2000:
        raise BistroError(f"Numeric literal {('-' if neg else '') + raw!r} exponent out of range", loc)
    tz = len(digits) - len(digits.rstrip("0"))
    sig = digits.rstrip("0")
    eff_scale = scale + tz
    if eff_scale >= 0:
        body = sig + ("0" * eff_scale)
        num = int(sig) * (10 ** eff_scale)
        frac = fractions.Fraction(-num if neg else num, 1)
    else:
        pt = len(sig) + eff_scale
        if pt > 0:
            body = sig[:pt] + "." + sig[pt:]
        else:
            body = "0." + ("0" * (-pt)) + sig
        num = int(sig)
        frac = fractions.Fraction(-num if neg else num, 10 ** (-eff_scale))
    canon = f"-{body}" if neg else body
    try:
        f64 = float(frac)
    except OverflowError:
        f64 = float("-inf") if neg else float("inf")
    if f64 == 0.0:
        f64 = 0.0
    return ExactDecimal(frac, canon, f64)


def int_range_host_spec(lo: int, hi: int) -> tuple[bool, int]:
    """Return (is_signed, byte_size) for the smallest standard integer holding [lo, hi]."""
    if lo >= 0:
        if hi <= 0xFF:
            return False, 1
        if hi <= 0xFFFF:
            return False, 2
        if hi <= 0xFFFFFFFF:
            return False, 4
        return False, 8
    if lo >= -128 and hi <= 127:
        return True, 1
    if lo >= -32768 and hi <= 32767:
        return True, 2
    if lo >= -(1 << 31) and hi <= (1 << 31) - 1:
        return True, 4
    return True, 8


def base_max_bits(t: TypeRef) -> int:
    if t.resolved is not None:
        return t.resolved.max_bits
    b = t.base
    if b == "bool":
        return 1
    if b in ("bytes", "string"):
        return 8
    if b == "int":
        return t.range_width
    if b == "fixed":
        return t.fixed_width
    if parse_qnorm_prim(b) is not None:
        return t.qnorm_width
    if b in FLOAT_BITS:
        return FLOAT_BITS[b]
    if b in LEB128_MAX_BITS:
        return LEB128_MAX_BITS[b]
    fp = parse_fixed_prim(b)
    if fp:
        return fp[1]
    raise AssertionError(f"Unknown base type: {b}")


def type_max_bits(t: TypeRef) -> int:
    elem = base_max_bits(t)
    if t.sparse:
        elem += 1
    if t.elem_optional:
        elem += 1
    if t.array_kind == "fixed":
        assert t.array_size is not None
        bits = t.array_size * elem
    elif t.array_kind == "bounded":
        assert t.array_size is not None
        bits = t.length_bits(False) + t.array_size * elem
    else:
        bits = elem
    if t.optional:
        bits += 1
    return bits


def base_zero_bits(t: TypeRef) -> int:
    if t.resolved is not None:
        if isinstance(t.resolved, EnumDecl):
            return 8 if t.resolved.is_varint else t.resolved.width
        if isinstance(t.resolved, FlagsDecl):
            return t.resolved.width
        if isinstance(t.resolved, (StructDecl, MessageDecl)):
            return t.resolved.zero_bits
        return 0
    b = t.base
    if b == "bool":
        return 1
    if b in ("bytes", "string"):
        return 8
    if b == "int":
        return t.range_width
    if b == "fixed":
        return t.fixed_width
    if parse_qnorm_prim(b) is not None:
        return t.qnorm_width
    if b in FLOAT_BITS:
        return FLOAT_BITS[b]
    if b in VARINT_BYTES:
        return 8
    fp = parse_fixed_prim(b)
    if fp:
        return fp[1]
    raise AssertionError(f"Unknown base type: {b}")


def type_zero_bits(t: TypeRef) -> int:
    if t.optional:
        return 1
    if t.array_kind == "bounded":
        return t.length_bits(False)
    elem = 1 if (t.elem_optional or t.sparse) else base_zero_bits(t)
    if t.array_kind == "fixed":
        assert t.array_size is not None
        return t.array_size * elem
    return elem


def type_has_align(t: TypeRef) -> bool:
    if t.resolved is not None and isinstance(t.resolved, (StructDecl, MessageDecl, UnionDecl)):
        return t.resolved.has_align
    return False


def max_bytes(bits: int) -> int:
    return (bits + 7) // 8


def pack_const_bit_chunks(f: Field, max_chunk_bits: int) -> list[tuple[int, int]]:
    """Pack a 'bit' or 'byte' directive into LSB-first (bit_width, value) chunks."""
    assert f.kind in ("bit", "byte") and 1 <= max_chunk_bits <= 64
    step = 1 if f.kind == "bit" else 8
    total_bits = step * len(f.const_values)
    acc = 0
    for idx, v in enumerate(f.const_values):
        acc |= v << (step * idx)
    chunks: list[tuple[int, int]] = []
    rem = total_bits
    cur = acc
    while rem > 0:
        w = min(rem, max_chunk_bits)
        chunks.append((w, cur & ((1 << w) - 1)))
        cur >>= w
        rem -= w
    return chunks


def format_field_comment(f: Field) -> str:
    """Return a concise, informative wire comment for generated code."""
    if f.kind == "reserved":
        return f"reserved {f.reserved_bits}b (zero padding)"
    if f.kind == "align":
        return f"align {f.align_bits}b (0..{f.align_bits - 1}b zero padding)"
    if f.kind == "bit":
        return f"bit {', '.join(str(v) for v in f.const_values)} ({f.const_bits}b wire constant)"
    if f.kind == "byte":
        return f"byte {', '.join(f'0x{v:02X}' for v in f.const_values)} ({f.const_bits}b wire constant)"
    assert f.type is not None
    t = f.type
    parts: list[str] = []
    if t.base == "int":
        parts.append(f"{t.range_width}b, int<{t.range_min}, {t.range_max}>")
    elif t.base == "fixed":
        parts.append(
            f"{t.fixed_width}b, fixed<{t.fixed_min_dec}, {t.fixed_max_dec}, {t.fixed_step_dec}>"
        )
    elif parse_qnorm_prim(t.base) is not None:
        sym = "sym" if t.qnorm_symmetric else "asym"
        parts.append(f"{t.qnorm_width}b, {t.base}<{t.qnorm_min:g}, {t.qnorm_max:g}> ({sym})")
    elif t.base in LEB128_MAX_BITS:
        parts.append(f"8..{LEB128_MAX_BITS[t.base]}b LEB128")
    elif t.base == "string":
        parts.append("8b/byte UTF-8")
    else:
        max_b = type_max_bits(t)
        if t.array_kind == "none" and not t.optional and not t.elem_optional and not t.sparse:
            parts.append(f"{max_b}b")
        else:
            parts.append(f"max {max_b}b")
    if t.array_kind == "fixed":
        parts.append(f"[{t.array_size}]")
    elif t.array_kind == "bounded":
        parts.append(f"[..{t.array_size}] ({t.length_bits(False)}b len, max {type_max_bits(t)}b)")
    mods = [
        m
        for m, on in (
            ("optional", t.optional),
            ("elem optional", t.elem_optional),
            ("sparse", t.sparse),
            ("clamped", t.clamped),
        )
        if on
    ]
    if mods:
        parts.append(", ".join(mods))
    if f.maskable:
        parts.append("maskable")
    return "wire: " + " | ".join(parts)


def fnv1a_32(data: bytes) -> int:
    h = 0x811C9DC5
    for b in data:
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


def write_if_changed(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        try:
            if path.read_text(encoding="utf-8") == content:
                return
        except OSError:
            pass
    path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Token:
    kind: str
    value: str
    loc: SourceLoc


@dataclasses.dataclass(frozen=True)
class Comment:
    text: str
    start_line: int
    end_line: int
    after_token_idx: int
    is_trailing: bool


def _clean_line_comment(raw: str) -> str:
    s = raw.rstrip("\r")
    if s.startswith("/"):
        s = s[1:]
    return s.strip()


def _clean_block_comment(raw: str) -> str:
    s = raw.replace("\r\n", "\n").replace("\r", "\n")
    if s.startswith("*") and (len(s) == 1 or s[1] != "*"):
        s = s[1:]
    lines = [re.sub(r"^\s*\*\s?", "", ln).rstrip() for ln in s.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if len(lines) == 1:
        return lines[0].strip()
    return "\n".join(lines).strip()


def tokenize_with_comments(text: str, path: Path) -> tuple[list[Token], list[Comment]]:
    tokens: list[Token] = []
    comments: list[Comment] = []
    i, n = 0, len(text)
    line, col = 1, 1

    while i < n:
        ch = text[i]
        if ch in " \t\r":
            i += 1
            col += 1
        elif ch == "\n":
            i += 1
            line += 1
            col = 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            start_line = line
            i += 2
            col += 2
            body_start = i
            while i < n and text[i] != "\n":
                i += 1
                col += 1
            after_idx = len(tokens) - 1
            is_trailing = after_idx >= 0 and tokens[after_idx].loc.line == start_line
            comments.append(
                Comment(
                    text=_clean_line_comment(text[body_start:i]),
                    start_line=start_line,
                    end_line=line,
                    after_token_idx=after_idx,
                    is_trailing=is_trailing,
                )
            )
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            start_loc = SourceLoc(path, line, col)
            start_line = line
            i += 2
            col += 2
            body_start = i
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] == "\n":
                    line += 1
                    col = 1
                else:
                    col += 1
                i += 1
            if i + 1 >= n:
                raise BistroError("Unterminated block comment", start_loc)
            body_end = i
            end_line = line
            i += 2
            col += 2
            after_idx = len(tokens) - 1
            is_trailing = after_idx >= 0 and tokens[after_idx].loc.line == start_line
            comments.append(
                Comment(
                    text=_clean_block_comment(text[body_start:body_end]),
                    start_line=start_line,
                    end_line=end_line,
                    after_token_idx=after_idx,
                    is_trailing=is_trailing,
                )
            )
        elif ch == "." and i + 1 < n and text[i + 1] == ".":
            tokens.append(Token("DOTDOT", "..", SourceLoc(path, line, col)))
            i += 2
            col += 2
        elif ch in ";.:={}[]-<>(),":
            tokens.append(Token(ch, ch, SourceLoc(path, line, col)))
            i += 1
            col += 1
        elif ch == '"':
            start_loc = SourceLoc(path, line, col)
            i += 1
            col += 1
            buf: list[str] = []
            while i < n and text[i] != '"':
                if text[i] in "\r\n":
                    raise BistroError("Unterminated string literal", start_loc)
                if text[i] == "\\":
                    if i + 1 >= n or text[i + 1] in "\r\n":
                        raise BistroError("Unterminated string literal", start_loc)
                    esc = text[i + 1]
                    esc_map = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
                    if esc not in esc_map:
                        raise BistroError(f"Invalid escape sequence '\\{esc}' in string literal", SourceLoc(path, line, col))
                    buf.append(esc_map[esc])
                    i += 2
                    col += 2
                    continue
                buf.append(text[i])
                i += 1
                col += 1
            if i >= n:
                raise BistroError("Unterminated string literal", start_loc)
            i += 1
            col += 1
            tokens.append(Token("STRING", "".join(buf), start_loc))
        elif ch.isdigit():
            start_loc = SourceLoc(path, line, col)
            j = i
            is_float = False
            if ch == "0" and i + 1 < n and text[i + 1] in "xX":
                j += 2
                while j < n and text[j] in "0123456789abcdefABCDEF_":
                    j += 1
                if j == i + 2 or (j < n and text[j].isalnum()):
                    bad_end = j + 1 if j < n and text[j].isalnum() else j
                    raise BistroError(f"Invalid integer literal {text[i:bad_end]!r}", start_loc)
            elif ch == "0" and i + 1 < n and text[i + 1] in "bB":
                j += 2
                while j < n and text[j] in "01_":
                    j += 1
                if j == i + 2 or (j < n and text[j].isalnum()):
                    bad_end = j + 1 if j < n and text[j].isalnum() else j
                    raise BistroError(f"Invalid binary integer literal {text[i:bad_end]!r}", start_loc)
            else:
                while j < n and (text[j].isdigit() or text[j] == "_"):
                    j += 1
                if j + 1 < n and text[j] == "." and text[j + 1].isdigit():
                    is_float = True
                    j += 1
                    while j < n and (text[j].isdigit() or text[j] == "_"):
                        j += 1
                if j < n and text[j] in "eE":
                    k = j + 1
                    if k < n and text[k] in "+-":
                        k += 1
                    if k < n and text[k].isdigit():
                        is_float = True
                        j = k
                        while j < n and (text[j].isdigit() or text[j] == "_"):
                            j += 1
            val = text[i:j]
            tokens.append(Token("FLOAT" if is_float else "INT", val, start_loc))
            col += j - i
            i = j
        elif ch.isalpha() or ch == "_":
            start_loc = SourceLoc(path, line, col)
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            tokens.append(Token("IDENT", text[i:j], start_loc))
            col += j - i
            i = j
        else:
            raise BistroError(f"Unexpected character {ch!r}", SourceLoc(path, line, col))

    tokens.append(Token("EOF", "", SourceLoc(path, line, col)))
    return tokens, comments


def tokenize(text: str, path: Path) -> list[Token]:
    return tokenize_with_comments(text, path)[0]


# ---------------------------------------------------------------------------
# Recursive-Descent Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, tokens: list[Token], path: Path, comments: list[Comment] | None = None) -> None:
        self.tokens = tokens
        self.path = path
        self.pos = 0
        self._comments_after: dict[int, list[Comment]] = {}
        for c in comments or ():
            self._comments_after.setdefault(c.after_token_idx, []).append(c)

    def _leading_doc(self, first_tok_idx: int, start_line: int) -> str:
        cands = self._comments_after.get(first_tok_idx - 1)
        if not cands:
            return ""
        parts: list[str] = []
        expected_line = start_line - 1
        for c in reversed(cands):
            if c.is_trailing:
                continue
            if c.end_line == expected_line:
                if c.text:
                    parts.append(c.text)
                expected_line = c.start_line - 1
            elif c.end_line < expected_line:
                break
        parts.reverse()
        return "\n".join(parts)

    def _trailing_doc(self, tok_idx: int) -> str:
        cands = self._comments_after.get(tok_idx)
        if not cands:
            return ""
        return "\n".join(c.text for c in cands if c.is_trailing and c.text)

    @staticmethod
    def _combine_doc(leading: str, trailing: str) -> str:
        if leading and trailing:
            return f"{leading}\n{trailing}"
        return leading or trailing

    def peek(self, offset: int = 0) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        if self.pos < len(self.tokens) - 1:
            self.pos += 1
        return tok

    def expect(self, kind: str, value: str | None = None) -> Token:
        tok = self.peek()
        if tok.kind != kind or (value is not None and tok.value != value):
            want = repr(value) if value is not None else kind
            raise BistroError(f"Expected {want}, got {tok.kind} ({tok.value!r})", tok.loc)
        return self.advance()

    def parse_uint(self) -> tuple[int, SourceLoc]:
        tok = self.expect("INT")
        try:
            val = int(tok.value.replace("_", ""), 0)
        except ValueError as e:
            raise BistroError(f"Invalid integer literal {tok.value!r}", tok.loc) from e
        return val, tok.loc

    def parse_int(self) -> tuple[int, SourceLoc]:
        neg = False
        loc = self.peek().loc
        if self.peek().kind == "-":
            self.advance()
            neg = True
        val, tok_loc = self.parse_uint()
        return (-val if neg else val), (loc if neg else tok_loc)

    def parse_decimal_number(self) -> tuple[ExactDecimal, SourceLoc]:
        neg = False
        loc = self.peek().loc
        if self.peek().kind == "-":
            self.advance()
            neg = True
        tok = self.peek()
        if tok.kind not in ("INT", "FLOAT"):
            raise BistroError(f"Expected number, got {tok.kind} ({tok.value!r})", tok.loc)
        self.advance()
        raw = tok.value.replace("_", "")
        if tok.kind == "INT" and raw.lower().startswith(("0x", "0b")):
            raise BistroError(f"Hex/binary integer {tok.value!r} not allowed as numeric parameter here", tok.loc)
        use_loc = loc if neg else tok.loc
        return parse_exact_decimal(neg, raw, use_loc), use_loc

    def parse_qual_ident(self) -> tuple[str, SourceLoc]:
        first = self.expect("IDENT")
        parts = [first.value]
        while self.peek().kind == ".":
            self.advance()
            parts.append(self.expect("IDENT").value)
        return ".".join(parts), first.loc

    def parse_bound(self) -> tuple[int | None, str | None, SourceLoc]:
        if self.peek().kind in ("INT", "-"):
            val, loc = self.parse_int()
            return val, None, loc
        ref, loc = self.parse_qual_ident()
        return None, ref, loc

    def parse_file(self) -> SchemaFile:
        # syntax = "bistro1";
        self.expect("IDENT", "syntax")
        self.expect("=")
        syn = self.expect("STRING")
        if syn.value != "bistro1":
            raise BistroError(f"Unsupported syntax {syn.value!r} (expected 'bistro1')", syn.loc)
        self.expect(";")

        # package a.b.c;
        self.expect("IDENT", "package")
        pkg, pkg_loc = self.parse_qual_ident()
        self.expect(";")

        # imports
        imports: list[tuple[str, SourceLoc]] = []
        while self.peek().kind == "IDENT" and self.peek().value == "import":
            self.advance()
            s = self.expect("STRING")
            self.expect(";")
            imports.append((s.value, s.loc))

        # declarations
        decls: list[Decl] = []
        consts: list[ConstDecl] = []
        while self.peek().kind != "EOF":
            tok = self.peek()
            if tok.kind == "IDENT" and tok.value == "const":
                consts.append(self.parse_const(pkg))
            elif tok.kind == "IDENT" and tok.value == "enum":
                decls.append(self.parse_enum(pkg))
            elif tok.kind == "IDENT" and tok.value == "flags":
                decls.append(self.parse_flags(pkg))
            elif tok.kind == "IDENT" and tok.value == "struct":
                decls.append(self.parse_struct(pkg))
            elif tok.kind == "IDENT" and tok.value == "message":
                decls.append(self.parse_message(pkg))
            elif tok.kind == "IDENT" and tok.value == "union":
                decls.append(self.parse_union(pkg))
            else:
                raise BistroError(f"Expected declaration, got {tok.value!r}", tok.loc)

        file_doc = "\n".join(c.text for c in self._comments_after.get(-1, ()) if c.text)
        return SchemaFile(
            path=self.path,
            package=pkg,
            imports=imports,
            decls=decls,
            consts=consts,
            package_loc=pkg_loc,
            doc=file_doc,
        )

    def _expect_decl_name(self, kind: str) -> str:
        tok = self.expect("IDENT")
        if tok.value in KEYWORDS or is_builtin_base(tok.value):
            raise BistroError(f"Invalid {kind} name {tok.value!r} (reserved keyword or built-in type)", tok.loc)
        return tok.value

    def parse_const(self, pkg: str) -> ConstDecl:
        first_idx = self.pos
        kw = self.expect("IDENT", "const")
        name = self._expect_decl_name("const")
        self.expect("=")
        val, _ = self.parse_int()
        semi_idx = self.pos
        self.expect(";")
        doc = self._combine_doc(self._leading_doc(first_idx, kw.loc.line), self._trailing_doc(semi_idx))
        return ConstDecl(name=name, fqn=f"{pkg}.{name}", package=pkg, value=val, loc=kw.loc, doc=doc)

    def parse_enum(self, pkg: str) -> EnumDecl:
        first_idx = self.pos
        kw = self.expect("IDENT", "enum")
        name = self._expect_decl_name("enum")
        self.expect(":")
        w_tok = self.expect("IDENT")
        raw_base = w_tok.value
        if raw_base == "uint8":
            base_type, width = "ubits8", 8
        elif raw_base == "int8":
            base_type, width = "sbits8", 8
        elif raw_base in VARINT_BYTES:
            base_type, width = raw_base, VARINT_BYTES[raw_base] * 8
        else:
            fp = parse_fixed_prim(raw_base)
            if fp and fp[0] == "ubits" and 1 <= fp[1] <= 64:
                base_type, width = raw_base, fp[1]
            elif fp and fp[0] == "sbits" and 2 <= fp[1] <= 64:
                base_type, width = raw_base, fp[1]
            else:
                raise BistroError(
                    f"Enum underlying type must be ubits1..ubits64, sbits2..sbits64, "
                    f"uint8/16/32/64, or int8/16/32/64, got {raw_base!r}",
                    w_tok.loc,
                )
        open_idx = self.pos
        self.expect("{")
        doc = self._combine_doc(self._leading_doc(first_idx, kw.loc.line), self._trailing_doc(open_idx))
        items: list[EnumItem] = []
        while self.peek().kind != "}":
            it_first = self.pos
            it_tok = self.expect("IDENT")
            if it_tok.value in KEYWORDS:
                raise BistroError(f"Enumerator name {it_tok.value!r} is a reserved keyword", it_tok.loc)
            self.expect("=")
            val, _ = self.parse_int()
            semi_idx = self.pos
            self.expect(";")
            it_doc = self._combine_doc(self._leading_doc(it_first, it_tok.loc.line), self._trailing_doc(semi_idx))
            items.append(EnumItem(name=it_tok.value, value=val, loc=it_tok.loc, doc=it_doc))
        close_tok = self.expect("}")
        return EnumDecl(
            name=name, fqn=f"{pkg}.{name}", package=pkg, base_type=base_type, width=width, items=items,
            loc=kw.loc, doc=doc, end_line=close_tok.loc.line,
        )

    def parse_flags(self, pkg: str) -> FlagsDecl:
        first_idx = self.pos
        kw = self.expect("IDENT", "flags")
        name = self._expect_decl_name("flags")
        self.expect(":")
        w_tok = self.expect("IDENT")
        raw_base = w_tok.value
        if raw_base == "uint8":
            base_type, width = "ubits8", 8
        else:
            fp = parse_fixed_prim(raw_base)
            if fp and fp[0] == "ubits" and 1 <= fp[1] <= 64:
                base_type, width = raw_base, fp[1]
            else:
                raise BistroError(
                    f"Flags underlying type must be ubits1..ubits64 or uint8, got {raw_base!r}",
                    w_tok.loc,
                )
        open_idx = self.pos
        self.expect("{")
        doc = self._combine_doc(self._leading_doc(first_idx, kw.loc.line), self._trailing_doc(open_idx))
        items: list[FlagsItem] = []
        while self.peek().kind != "}":
            it_first = self.pos
            it_tok = self.expect("IDENT")
            if it_tok.value in KEYWORDS:
                raise BistroError(f"Flag name {it_tok.value!r} is a reserved keyword", it_tok.loc)
            self.expect("=")
            bit_val, _ = self.parse_uint()
            semi_idx = self.pos
            self.expect(";")
            it_doc = self._combine_doc(self._leading_doc(it_first, it_tok.loc.line), self._trailing_doc(semi_idx))
            items.append(FlagsItem(name=it_tok.value, bit=bit_val, loc=it_tok.loc, doc=it_doc))
        close_tok = self.expect("}")
        return FlagsDecl(
            name=name, fqn=f"{pkg}.{name}", package=pkg, base_type=base_type, width=width, items=items,
            loc=kw.loc, doc=doc, end_line=close_tok.loc.line,
        )

    def parse_type(self, allow_sparse: bool = True) -> TypeRef:
        mods: set[str] = set()
        loc = self.peek().loc

        while (
            self.peek().kind == "IDENT"
            and self.peek().value in {"optional", "sparse", "clamped"}
            and self.peek(1).kind != "."
        ):
            m_tok = self.advance()
            if m_tok.value == "sparse" and not allow_sparse:
                raise BistroError("'sparse' modifier is not allowed on union variants", m_tok.loc)
            if m_tok.value in mods:
                hint = (
                    " (use 'optional (optional T) name[..Max];' for an optional array of optional elements)"
                    if m_tok.value == "optional"
                    else ""
                )
                raise BistroError(f"Duplicate modifier {m_tok.value!r}{hint}", m_tok.loc)
            mods.add(m_tok.value)

        parenthesized = False
        elem_mods: set[str] = set()
        if self.peek().kind == "(":
            paren_tok = self.advance()
            parenthesized = True
            if not mods:
                loc = paren_tok.loc
            if "sparse" in mods:
                raise BistroError(
                    "'sparse' is an element modifier; place it inside '(...)' (e.g. 'optional (optional sparse T) name[..Max];')",
                    paren_tok.loc,
                )
            if "clamped" in mods:
                raise BistroError("'clamped' is an element modifier; place it inside '(...)'", paren_tok.loc)
            while (
                self.peek().kind == "IDENT"
                and self.peek().value in {"optional", "sparse", "clamped"}
                and self.peek(1).kind != "."
            ):
                em_tok = self.advance()
                if em_tok.value == "sparse" and not allow_sparse:
                    raise BistroError("'sparse' modifier is not allowed on union variants", em_tok.loc)
                if em_tok.value in elem_mods:
                    raise BistroError(f"Duplicate element modifier {em_tok.value!r}", em_tok.loc)
                elem_mods.add(em_tok.value)

        base, base_loc = self.parse_qual_ident()
        if not mods and not parenthesized:
            loc = base_loc
        if PRIMITIVE_FIXED_LEADZERO_RE.match(base) or QNORM_LEADZERO_RE.match(base):
            raise BistroError(f"Invalid leading zero in bit-width type {base!r}", base_loc)

        t = TypeRef(
            base=base,
            optional=("optional" in mods),
            elem_optional=("optional" in elem_mods),
            sparse=("sparse" in elem_mods) if parenthesized else ("sparse" in mods),
            clamped=("clamped" in elem_mods) if parenthesized else ("clamped" in mods),
            parenthesized_elem=parenthesized,
            loc=loc,
        )

        if base == "int":
            self.expect("<")
            rmin, rmin_ref, rmin_loc = self.parse_bound()
            self.expect(",")
            rmax, rmax_ref, rmax_loc = self.parse_bound()
            self.expect(">")
            t.range_min = rmin
            t.range_max = rmax
            t.range_min_ref = rmin_ref
            t.range_max_ref = rmax_ref
            t.range_min_loc = rmin_loc
            t.range_max_loc = rmax_loc
        elif parse_qnorm_prim(base) is not None:
            w = parse_qnorm_prim(base)
            assert w is not None
            if not (2 <= w <= 24):
                raise BistroError(f"Invalid bit width in {base!r} (allowed qnorm2..qnorm24)", base_loc)
            self.expect("<")
            dmin, dmin_loc = self.parse_decimal_number()
            self.expect(",")
            dmax, dmax_loc = self.parse_decimal_number()
            self.expect(">")
            min_f = f32_round(dmin.f64)
            max_f = f32_round(dmax.f64)
            if not (math.isfinite(min_f) and math.isfinite(max_f)):
                raise BistroError(f"qnorm bounds must be finite float32 values", dmin_loc)
            if not (min_f < max_f):
                raise BistroError(f"qnorm requires min < max (got {min_f} >= {max_f})", dmax_loc)
            t.qnorm_width = w
            t.qnorm_min = 0.0 if min_f == 0.0 else min_f
            t.qnorm_max = 0.0 if max_f == 0.0 else max_f
            t.qnorm_min_bits = f32_bits_canon(t.qnorm_min)
            t.qnorm_max_bits = f32_bits_canon(t.qnorm_max)
            t.qnorm_symmetric = (t.qnorm_min == -t.qnorm_max)
            if t.qnorm_symmetric:
                t.qnorm_exact_zero = True
                t.qnorm_q_zero = 0
            elif t.qnorm_min == 0.0:
                t.qnorm_exact_zero = True
                t.qnorm_q_zero = 0
            elif t.qnorm_max == 0.0:
                t.qnorm_exact_zero = True
                t.qnorm_q_zero = (1 << w) - 1
            elif t.qnorm_min < 0.0 < t.qnorm_max:
                m = (1 << w) - 1
                fmin = fractions.Fraction(t.qnorm_min)
                fmax = fractions.Fraction(t.qnorm_max)
                r0 = (-fmin * m) / (fmax - fmin)
                if r0.denominator == 1:
                    t.qnorm_exact_zero = True
                    t.qnorm_q_zero = r0.numerator
                else:
                    t.qnorm_exact_zero = False
                    t.qnorm_q_zero = 0
            else:
                t.qnorm_exact_zero = False
                t.qnorm_q_zero = 0
        elif base == "fixed":
            self.expect("<")
            dmin, dmin_loc = self.parse_decimal_number()
            self.expect(",")
            dmax, dmax_loc = self.parse_decimal_number()
            self.expect(",")
            dstep, dstep_loc = self.parse_decimal_number()
            self.expect(">")
            if dstep.frac <= 0:
                raise BistroError(f"fixed step must be > 0 (got {dstep.canon})", dstep_loc)
            if dmin.frac >= dmax.frac:
                raise BistroError(f"fixed requires min < max (got {dmin.canon} >= {dmax.canon})", dmax_loc)
            ratio = (dmax.frac - dmin.frac) / dstep.frac
            if ratio.denominator != 1:
                raise BistroError(
                    f"fixed (max - min) must be an exact integer multiple of step ({dmax.canon} - {dmin.canon}) / {dstep.canon}",
                    dstep_loc,
                )
            steps = ratio.numerator
            if not (1 <= steps <= (1 << 24) - 1):
                raise BistroError(
                    f"fixed step count {steps} out of range 1..{(1 << 24) - 1}",
                    dstep_loc,
                )
            if not (math.isfinite(dmin.f64) and math.isfinite(dmax.f64) and math.isfinite(dstep.f64) and dstep.f64 > 0.0):
                raise BistroError("fixed min/max/step must be finite float values", dmin_loc)
            min_f = f32_round(dmin.f64)
            max_f = f32_round(dmax.f64)
            if not (math.isfinite(min_f) and math.isfinite(max_f)) or not (min_f < max_f):
                raise BistroError("fixed min/max must be finite float32 values with f32(min) < f32(max)", dmin_loc)
            t.fixed_min_dec = dmin.canon
            t.fixed_max_dec = dmax.canon
            t.fixed_step_dec = dstep.canon
            t.fixed_min = 0.0 if dmin.f64 == 0.0 else dmin.f64
            t.fixed_max = 0.0 if dmax.f64 == 0.0 else dmax.f64
            t.fixed_step = dstep.f64
            t.fixed_steps = steps
            t.fixed_width = ceil_log2(steps + 1)
            if dmin.frac <= 0 <= dmax.frac:
                r0 = (-dmin.frac) / dstep.frac
                if r0.denominator == 1:
                    t.fixed_exact_zero = True
                    t.fixed_q_zero = r0.numerator
                else:
                    t.fixed_exact_zero = False
                    t.fixed_q_zero = 0

        if parenthesized:
            self.expect(")")

        if self.peek().kind == "[":
            raise BistroError(
                "Array bounds must follow the field name (e.g. 'uint8 items[..8];')",
                self.peek().loc,
            )

        return t

    def _parse_array_suffix(self, t: TypeRef) -> None:
        if self.peek().kind != "[":
            return
        self.advance()
        if self.peek().kind == "DOTDOT":
            self.advance()
            t.array_kind = "bounded"
        else:
            t.array_kind = "fixed"
        t.array_size, t.array_bound_ref, t.array_bound_loc = self.parse_bound()
        self.expect("]")

    def parse_member(self) -> Field:
        first_idx = self.pos
        tok = self.peek()
        start_line = tok.loc.line
        if tok.kind == "IDENT" and tok.value == "reserved":
            kw = self.advance()
            nbits, nloc = self.parse_int()
            semi_idx = self.pos
            self.expect(";")
            if not (1 <= nbits <= 64):
                raise BistroError(f"reserved bit count must be in 1..64, got {nbits}", nloc)
            doc = self._combine_doc(self._leading_doc(first_idx, start_line), self._trailing_doc(semi_idx))
            return Field(
                name="", type=None, loc=kw.loc, kind="reserved", reserved_bits=nbits,
                doc=doc, start_line=start_line,
            )
        if tok.kind == "IDENT" and tok.value == "align":
            kw = self.advance()
            abits, aloc = self.parse_int()
            semi_idx = self.pos
            self.expect(";")
            if abits not in VALID_ALIGNMENTS:
                raise BistroError(f"align must be one of 2, 4, 8, 16, 32, 64, got {abits}", aloc)
            doc = self._combine_doc(self._leading_doc(first_idx, start_line), self._trailing_doc(semi_idx))
            return Field(
                name="", type=None, loc=kw.loc, kind="align", align_bits=abits,
                doc=doc, start_line=start_line,
            )
        if tok.kind == "IDENT" and tok.value in ("bit", "byte"):
            kw = self.advance()
            dkind: Literal["bit", "byte"] = "bit" if kw.value == "bit" else "byte"
            items: list[tuple[int | None, str | None, SourceLoc]] = [self.parse_bound()]
            while self.peek().kind == ",":
                self.advance()
                items.append(self.parse_bound())
            semi_idx = self.pos
            self.expect(";")
            doc = self._combine_doc(self._leading_doc(first_idx, start_line), self._trailing_doc(semi_idx))
            return Field(
                name="", type=None, loc=kw.loc, kind=dkind, const_items=items,
                doc=doc, start_line=start_line,
            )

        t = self.parse_type(allow_sparse=True)
        name_tok = self.expect("IDENT")
        if name_tok.value in KEYWORDS:
            raise BistroError(f"Field name {name_tok.value!r} is a reserved keyword", name_tok.loc)
        self._parse_array_suffix(t)
        semi_idx = self.pos
        self.expect(";")
        doc = self._combine_doc(self._leading_doc(first_idx, start_line), self._trailing_doc(semi_idx))
        return Field(name=name_tok.value, type=t, loc=name_tok.loc, kind="field", doc=doc, start_line=start_line)

    def parse_struct(self, pkg: str) -> StructDecl:
        first_idx = self.pos
        kw = self.expect("IDENT", "struct")
        name = self._expect_decl_name("struct")
        open_idx = self.pos
        self.expect("{")
        doc = self._combine_doc(self._leading_doc(first_idx, kw.loc.line), self._trailing_doc(open_idx))
        fields: list[Field] = []
        while self.peek().kind != "}":
            fields.append(self.parse_member())
        close_tok = self.expect("}")
        return StructDecl(
            name=name, fqn=f"{pkg}.{name}", package=pkg, fields=fields,
            loc=kw.loc, doc=doc, end_line=close_tok.loc.line,
        )

    def parse_message(self, pkg: str) -> MessageDecl:
        first_idx = self.pos
        kw = self.expect("IDENT", "message")
        name = self._expect_decl_name("message")
        open_idx = self.pos
        self.expect("{")
        doc = self._combine_doc(self._leading_doc(first_idx, kw.loc.line), self._trailing_doc(open_idx))
        fields: list[Field] = []
        while self.peek().kind != "}":
            fields.append(self.parse_member())
        close_tok = self.expect("}")
        return MessageDecl(
            name=name, fqn=f"{pkg}.{name}", package=pkg, fields=fields,
            loc=kw.loc, doc=doc, end_line=close_tok.loc.line,
        )

    def parse_union(self, pkg: str) -> UnionDecl:
        first_idx = self.pos
        kw = self.expect("IDENT", "union")
        name = self._expect_decl_name("union")
        open_idx = self.pos
        self.expect("{")
        doc = self._combine_doc(self._leading_doc(first_idx, kw.loc.line), self._trailing_doc(open_idx))
        variants: list[UnionVariant] = []
        while self.peek().kind != "}":
            v_first = self.pos
            v_start_line = self.peek().loc.line
            if self.peek().kind == "IDENT" and self.peek(1).kind == ";":
                v_tok = self.advance()
                if v_tok.value in KEYWORDS or is_builtin_base(v_tok.value):
                    raise BistroError(f"Invalid unit variant name {v_tok.value!r}", v_tok.loc)
                semi_idx = self.pos
                self.expect(";")
                v_doc = self._combine_doc(self._leading_doc(v_first, v_start_line), self._trailing_doc(semi_idx))
                variants.append(
                    UnionVariant(name=v_tok.value, type=None, loc=v_tok.loc, doc=v_doc, start_line=v_start_line)
                )
            else:
                t = self.parse_type(allow_sparse=False)
                v_tok = self.expect("IDENT")
                if v_tok.value in KEYWORDS:
                    raise BistroError(f"Variant name {v_tok.value!r} is a reserved keyword", v_tok.loc)
                self._parse_array_suffix(t)
                semi_idx = self.pos
                self.expect(";")
                v_doc = self._combine_doc(self._leading_doc(v_first, v_start_line), self._trailing_doc(semi_idx))
                variants.append(
                    UnionVariant(name=v_tok.value, type=t, loc=v_tok.loc, doc=v_doc, start_line=v_start_line)
                )
        close_tok = self.expect("}")
        return UnionDecl(
            name=name, fqn=f"{pkg}.{name}", package=pkg, variants=variants,
            loc=kw.loc, doc=doc, end_line=close_tok.loc.line,
        )


# ---------------------------------------------------------------------------
# Import Loading, Semantic Validation, Topological Sort, & SchemaHash
# ---------------------------------------------------------------------------

def _find_import(rel: str, from_file: Path, include_dirs: list[Path], loc: SourceLoc) -> Path:
    candidates = [from_file.parent / rel, *(d / rel for d in include_dirs)]
    for c in candidates:
        if c.is_file():
            return c.resolve()
    raise BistroError(f"Cannot resolve import {rel!r}", loc)


def _compute_rel_path(path: Path, root_dir: Path, include_dirs: list[Path]) -> Path:
    for base in (*include_dirs, root_dir):
        try:
            return path.relative_to(base)
        except ValueError:
            pass
    return Path(path.name)


MAX_PACKET_BYTES = 254
MAX_PACKET_BITS = MAX_PACKET_BYTES * 8  # 2032
MAX_FIELDS = 32
MAX_MEMBERS = 64
MAX_UNION_VARIANTS = 255
MAX_ARRAY_BOUND = 254


def _resolve_symbol(
    ref: str,
    kind_label: str,
    loc: SourceLoc | None,
    file: SchemaFile,
    table: dict[str, Decl] | dict[str, ConstDecl],
    owner_file: dict[str, SchemaFile],
    visible_files: set[Path],
):
    if "." in ref:
        item = table.get(ref)
        if item is None:
            raise BistroError(f"Unknown {kind_label} {ref!r}", loc)
        owner = owner_file[item.fqn]
        if owner.path not in visible_files:
            raise BistroError(
                f"{kind_label.capitalize()} {item.fqn!r} is not visible in {file.path.name} "
                f"(missing import {owner.path.name!r})",
                loc,
            )
        return item

    same_pkg = table.get(f"{file.package}.{ref}")
    if same_pkg is not None and owner_file[same_pkg.fqn].path in visible_files:
        return same_pkg

    matches = [d for d in table.values() if d.name == ref and owner_file[d.fqn].path in visible_files]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        fqns = ", ".join(m.fqn for m in matches)
        raise BistroError(f"Ambiguous {kind_label} {ref!r} (matches: {fqns}); qualify with package", loc)
    if same_pkg is not None:
        owner = owner_file[same_pkg.fqn]
        raise BistroError(
            f"{kind_label.capitalize()} {same_pkg.fqn!r} is not visible in {file.path.name} "
            f"(missing import {owner.path.name!r})",
            loc,
        )
    raise BistroError(f"Unknown {kind_label} {ref!r}", loc)


def _validate_and_normalize_type(
    t: TypeRef,
    file: SchemaFile,
    all_types: dict[str, Decl],
    all_consts: dict[str, ConstDecl],
    decl_file: dict[str, SchemaFile],
    const_file: dict[str, SchemaFile],
    visible_files: set[Path],
) -> None:
    if t.base == "uint8":
        t.base = "ubits8"
    elif t.base == "int8":
        t.base = "sbits8"

    if t.array_kind != "none":
        if t.array_bound_ref is not None:
            c = _resolve_symbol(
                t.array_bound_ref, "const", t.array_bound_loc or t.loc, file, all_consts, const_file, visible_files
            )
            t.array_size = c.value
        if t.array_size is None or not (1 <= t.array_size <= MAX_ARRAY_BOUND):
            raise BistroError(f"Array bound must be in 1..{MAX_ARRAY_BOUND}", t.array_bound_loc or t.loc)

    if t.parenthesized_elem:
        if t.array_kind == "none":
            raise BistroError("Parenthesized element type requires an array bound ('[N]' or '[..Max]')", t.loc)
        if t.base in ("bytes", "string"):
            raise BistroError(f"Parenthesized element type is not allowed on {t.base!r}", t.loc)

    if t.base == "int":
        if t.range_min_ref is not None:
            c = _resolve_symbol(
                t.range_min_ref, "const", t.range_min_loc or t.loc, file, all_consts, const_file, visible_files
            )
            t.range_min = c.value
        if t.range_max_ref is not None:
            c = _resolve_symbol(
                t.range_max_ref, "const", t.range_max_loc or t.loc, file, all_consts, const_file, visible_files
            )
            t.range_max = c.value
        assert t.range_min is not None and t.range_max is not None
        if t.range_min >= t.range_max:
            raise BistroError(f"int<min, max> requires min < max ({t.range_min} >= {t.range_max})", t.loc)
        if t.range_min < 0:
            if t.range_min < -(1 << 63) or t.range_max > (1 << 63) - 1:
                raise BistroError("Signed int<min, max> bounds must fit in int64", t.loc)
            t.range_signed = True
        else:
            if t.range_max > (1 << 64) - 1:
                raise BistroError("Unsigned int<min, max> bounds must fit in uint64", t.loc)
            t.range_signed = False
        span = t.range_max - t.range_min
        w = ceil_log2(span + 1)
        if not (1 <= w <= 64):
            raise BistroError(f"int<{t.range_min}, {t.range_max}> span requires {w} bits (max 64)", t.loc)
        t.range_width = w
        return

    if parse_qnorm_prim(t.base) is not None or t.base == "fixed":
        return

    fp = parse_fixed_prim(t.base)
    if fp:
        kind, w = fp
        lo, hi = {"ubits": (1, 64), "sbits": (2, 64)}[kind]
        if not (lo <= w <= hi):
            raise BistroError(f"Invalid bit width in {t.base!r} (allowed {kind}{lo}..{kind}{hi})", t.loc)
        return

    if t.base in ("bytes", "string"):
        if t.array_kind == "none":
            raise BistroError(f"{t.base!r} requires a fixed or bounded length ({t.base}[N] or {t.base}[..Max])", t.loc)
        if t.sparse:
            raise BistroError(f"'sparse' is not allowed on {t.base!r}", t.loc)
        if t.clamped:
            raise BistroError(f"'clamped' is not allowed on {t.base!r}", t.loc)
        return

    if t.base in ("bool", *VARINT_BYTES, *FLOAT_BITS):
        if t.clamped:
            raise BistroError(f"'clamped' is not allowed on {t.base!r}", t.loc)
        return

    if t.clamped:
        raise BistroError(f"'clamped' is not allowed on user-defined type {t.base!r}", t.loc)

    decl = _resolve_symbol(t.base, "type", t.loc, file, all_types, decl_file, visible_files)
    t.resolved = decl
    t.base = decl.fqn


def _type_can_be_zero(t: TypeRef) -> bool:
    if t.optional or t.elem_optional or t.sparse or t.array_kind == "bounded":
        return True
    if t.base == "int":
        assert t.range_min is not None and t.range_max is not None
        return t.range_min <= 0 <= t.range_max
    if parse_qnorm_prim(t.base) is not None:
        return t.qnorm_exact_zero
    if t.base == "fixed":
        return t.fixed_exact_zero
    if t.resolved is None:
        return True
    if isinstance(t.resolved, UnionDecl):
        return False
    if isinstance(t.resolved, FlagsDecl):
        return True
    if isinstance(t.resolved, (StructDecl, MessageDecl)):
        return t.resolved.can_be_zero
    return t.resolved.has_zero  # EnumDecl


def _canonical_type_sig(t: TypeRef) -> str:
    b = t.base
    if t.resolved is not None:
        prefix = {EnumDecl: "E", FlagsDecl: "F", StructDecl: "S", MessageDecl: "M", UnionDecl: "U"}[type(t.resolved)]
        sig = f"{prefix}({t.resolved.fqn})"
    elif b == "bool":
        sig = "b"
    elif b == "bytes":
        sig = "bytes"
    elif b == "string":
        sig = "str"
    elif b == "int":
        sig = f"r({t.range_min},{t.range_max})"
    elif parse_qnorm_prim(b) is not None:
        sig = f"qn{t.qnorm_width}({t.qnorm_min_bits:08x},{t.qnorm_max_bits:08x})"
    elif b == "fixed":
        sig = f"fx({t.fixed_min_dec},{t.fixed_max_dec},{t.fixed_step_dec})"
    elif b in VARINT_BYTES:
        sig = f"v{'u' if b.startswith('u') else 's'}{VARINT_BYTES[b] * 8}"
    elif b in FLOAT_BITS:
        sig = f"f{FLOAT_BITS[b]}"
    else:
        fp = parse_fixed_prim(b)
        assert fp is not None
        tag = "u" if fp[0] == "ubits" else "s"
        sig = f"{tag}{fp[1]}"

    if t.sparse:
        sig = f"~{sig}"
    if t.elem_optional:
        sig = f"(?{sig})"
    if t.array_kind == "fixed":
        sig = f"{sig}[{t.array_size}]"
    elif t.array_kind == "bounded":
        sig = f"{sig}[..{t.array_size}]"
    if t.optional:
        sig = f"?{sig}"
    return sig


def _canonical_member_sig(f: Field) -> str:
    if f.kind == "reserved":
        return f"_res:{f.reserved_bits}"
    if f.kind == "align":
        return f"_aln:{f.align_bits}"
    if f.kind == "bit":
        return "_bit:" + "".join(str(b) for b in f.const_values)
    if f.kind == "byte":
        return "_byte:0x" + "".join(f"{b:02x}" for b in f.const_values)
    assert f.type is not None
    return f"{f.name}:{_canonical_type_sig(f.type)}"


def _compute_canonical_desc(all_types: dict[str, Decl]) -> str:
    parts: list[str] = []
    for fqn in sorted(all_types):
        d = all_types[fqn]
        if isinstance(d, EnumDecl):
            items = ",".join(f"{it.name}={it.value}" for it in sorted(d.items, key=lambda x: x.value))
            parts.append(f"E:{fqn}:{d.canonical_type_sig}:{items};")
        elif isinstance(d, FlagsDecl):
            items = ",".join(f"{it.name}={it.bit}" for it in sorted(d.items, key=lambda x: x.bit))
            parts.append(f"F:{fqn}:{d.canonical_type_sig}:{items};")
        elif isinstance(d, StructDecl):
            fs = ",".join(_canonical_member_sig(f) for f in d.fields)
            parts.append(f"S:{fqn}:{fs};")
        elif isinstance(d, MessageDecl):
            fs = ",".join(_canonical_member_sig(f) for f in d.fields)
            parts.append(f"M:{fqn}:{fs};")
        elif isinstance(d, UnionDecl):
            vs = ",".join(
                f"{v.name}:{_canonical_type_sig(v.type) if v.type else 'unit'}"
                for v in d.variants
            )
            parts.append(f"U:{fqn}:{vs};")
    return "".join(parts)


_LOWER_SNAKE_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
_UPPER_CAMEL_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
_UPPER_SNAKE_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$")


def _check_naming_warnings(files: dict[Path, SchemaFile]) -> list[str]:
    warnings: list[str] = []
    for sf in files.values():
        pkg_loc = sf.package_loc or SourceLoc(sf.path, 1, 1)
        for seg in sf.package.split("."):
            if not _LOWER_SNAKE_RE.match(seg):
                warnings.append(f"{pkg_loc}: package segment {seg!r} should be lower_snake_case")
        for c in sf.consts:
            if not _UPPER_SNAKE_RE.match(c.name):
                warnings.append(f"{c.loc}: const name {c.name!r} should be UPPER_SNAKE_CASE")
        for d in sf.decls:
            kind = type(d).__name__.removesuffix("Decl").lower()
            if not _UPPER_CAMEL_RE.match(d.name):
                warnings.append(f"{d.loc}: {kind} name {d.name!r} should be CamelCase")
            if isinstance(d, EnumDecl):
                for it in d.items:
                    if not _UPPER_SNAKE_RE.match(it.name):
                        warnings.append(f"{it.loc}: enum value {it.name!r} in {d.fqn} should be UPPER_SNAKE_CASE")
            elif isinstance(d, FlagsDecl):
                for it in d.items:
                    if not _UPPER_SNAKE_RE.match(it.name):
                        warnings.append(f"{it.loc}: flag {it.name!r} in {d.fqn} should be UPPER_SNAKE_CASE")
            elif isinstance(d, (StructDecl, MessageDecl)):
                if isinstance(d, MessageDecl) and d.mask_bits > 0:
                    for f in d.fields:
                        if f.kind == "field":
                            break
                        if f.kind in ("bit", "byte"):
                            warnings.append(
                                f"{f.loc}: leading {f.kind!r} in message {d.fqn} follows the 1-bit message mode header "
                                f"on the wire (not wire bit 0); use 'struct' for a fixed wire header"
                            )
                            break
                for f in d.named_fields:
                    if not _LOWER_SNAKE_RE.match(f.name):
                        warnings.append(f"{f.loc}: field {f.name!r} in {d.fqn} should be lower_snake_case")
            elif isinstance(d, UnionDecl):
                for v in d.variants:
                    if v.type is None:
                        if not _UPPER_CAMEL_RE.match(v.name):
                            warnings.append(f"{v.loc}: unit variant {v.name!r} in {d.fqn} should be CamelCase")
                    else:
                        if not _LOWER_SNAKE_RE.match(v.name):
                            warnings.append(f"{v.loc}: variant {v.name!r} in {d.fqn} should be lower_snake_case")
    return warnings


def compile_schema(root_path: Path, include_dirs: list[Path] | None = None) -> CompiledUnit:
    include_dirs = [p.resolve() for p in (include_dirs or [])]
    root_resolved = root_path.resolve()

    files: dict[Path, SchemaFile] = {}
    loading: list[Path] = []

    def load_file(path: Path) -> SchemaFile:
        if path in files:
            return files[path]
        if path in loading:
            chain = " -> ".join(str(p.name) for p in [*loading, path])
            raise BistroError(f"Cyclic import detected: {chain}")
        loading.append(path)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise BistroError(f"Schema file {path} is not valid UTF-8: {exc}") from exc
        toks, comments = tokenize_with_comments(text, path)
        sf = Parser(toks, path, comments).parse_file()
        for rel, loc in sf.imports:
            imp_path = _find_import(rel, path, include_dirs, loc)
            sf.resolved_imports.append(imp_path)
            load_file(imp_path)
        loading.pop()
        files[path] = sf
        return sf

    root = load_file(root_resolved)

    # Index all declarations and check output path collisions
    all_types: dict[str, Decl] = {}
    all_consts: dict[str, ConstDecl] = {}
    decl_file: dict[str, SchemaFile] = {}
    const_file: dict[str, SchemaFile] = {}
    seen_rel: dict[str, Path] = {}
    for sf in files.values():
        sf.rel_path = _compute_rel_path(sf.path, root_resolved.parent, include_dirs)
        rel_key = sf.rel_path.with_suffix("").as_posix().lower()
        if rel_key in seen_rel and seen_rel[rel_key] != sf.path:
            raise BistroError(
                f"Conflicting schema file paths {sf.rel_path.as_posix()!r} and {seen_rel[rel_key].name!r}",
                sf.package_loc,
            )
        seen_rel[rel_key] = sf.path
        for c in sf.consts:
            if c.fqn in all_consts or c.fqn in all_types:
                raise BistroError(f"Duplicate declaration {c.fqn!r}", c.loc)
            if not (-(1 << 63) <= c.value <= (1 << 64) - 1):
                raise BistroError(f"Constant {c.fqn} value {c.value} out of 64-bit integer range", c.loc)
            all_consts[c.fqn] = c
            const_file[c.fqn] = sf
        for d in sf.decls:
            if d.fqn in all_types or d.fqn in all_consts:
                raise BistroError(f"Duplicate declaration {d.fqn!r}", d.loc)
            all_types[d.fqn] = d
            decl_file[d.fqn] = sf

    # Validate individual declarations & resolve type references
    for sf in files.values():
        visible_files = {sf.path, *sf.resolved_imports}
        for d in sf.decls:
            if isinstance(d, EnumDecl):
                if not d.items:
                    raise BistroError(f"Enum {d.fqn} must have at least 1 enumerator", d.loc)
                lo_val, hi_val = d.value_range
                seen_names: set[str] = set()
                seen_vals: set[int] = set()
                for it in d.items:
                    if it.name in seen_names:
                        raise BistroError(f"Duplicate enumerator {it.name!r} in {d.fqn}", it.loc)
                    if it.value in seen_vals:
                        raise BistroError(f"Duplicate enum value {it.value} in {d.fqn}", it.loc)
                    if not (lo_val <= it.value <= hi_val):
                        raise BistroError(
                            f"Enum value {it.value} out of range for {d.base_type} ([{lo_val}, {hi_val}])",
                            it.loc,
                        )
                    seen_names.add(it.name)
                    seen_vals.add(it.value)
                if not d.has_zero:
                    raise BistroError(f"Enum {d.fqn} must define an enumerator with value 0", d.loc)
            elif isinstance(d, FlagsDecl):
                if not d.items:
                    raise BistroError(f"Flags {d.fqn} must have at least 1 flag entry", d.loc)
                seen_names = set()
                seen_bits: set[int] = set()
                mask = 0
                for it in d.items:
                    if it.name in seen_names:
                        raise BistroError(f"Duplicate flag {it.name!r} in {d.fqn}", it.loc)
                    if not (0 <= it.bit < d.width):
                        raise BistroError(
                            f"Flag {it.name!r} bit index {it.bit} out of range for {d.base_type} (0..{d.width - 1})",
                            it.loc,
                        )
                    if it.bit in seen_bits:
                        raise BistroError(f"Duplicate bit index {it.bit} in {d.fqn}", it.loc)
                    seen_names.add(it.name)
                    seen_bits.add(it.bit)
                    mask |= 1 << it.bit
                d.valid_mask = mask
            elif isinstance(d, (StructDecl, MessageDecl)):
                kind_lbl = "Message" if isinstance(d, MessageDecl) else "Struct"
                if len(d.named_fields) > MAX_FIELDS:
                    raise BistroError(f"{kind_lbl} {d.fqn} has {len(d.named_fields)} named fields (max {MAX_FIELDS})", d.loc)
                if len(d.fields) > MAX_MEMBERS:
                    raise BistroError(f"{kind_lbl} {d.fqn} has {len(d.fields)} members (max {MAX_MEMBERS})", d.loc)
                seen_fields: set[str] = set()
                for f in d.fields:
                    if f.kind in ("bit", "byte"):
                        hi = 1 if f.kind == "bit" else 255
                        vals: list[int] = []
                        for raw_v, ref, iloc in f.const_items:
                            if ref is not None:
                                c = _resolve_symbol(ref, "const", iloc, sf, all_consts, const_file, visible_files)
                                v = c.value
                            else:
                                assert raw_v is not None
                                v = raw_v
                            if not (0 <= v <= hi):
                                raise BistroError(f"'{f.kind}' value must be in 0..{hi}, got {v}", iloc)
                            vals.append(v)
                        f.const_values = vals
                        f.const_bits = len(vals) if f.kind == "bit" else 8 * len(vals)
                        f.const_nonzero = any(v != 0 for v in vals)
                        continue
                    if f.kind != "field":
                        continue
                    assert f.type is not None
                    if f.name in seen_fields:
                        raise BistroError(f"Duplicate field {f.name!r} in {d.fqn}", f.loc)
                    seen_fields.add(f.name)
                    _validate_and_normalize_type(
                        f.type, sf, all_types, all_consts, decl_file, const_file, visible_files
                    )
            elif isinstance(d, UnionDecl):
                if not d.variants:
                    raise BistroError(f"Union {d.fqn} must have at least 1 variant", d.loc)
                if len(d.variants) > MAX_UNION_VARIANTS:
                    raise BistroError(f"Union {d.fqn} has {len(d.variants)} variants (max {MAX_UNION_VARIANTS})", d.loc)
                seen_vars: set[str] = set()
                for v in d.variants:
                    if v.name in seen_vars:
                        raise BistroError(f"Duplicate variant {v.name!r} in {d.fqn}", v.loc)
                    seen_vars.add(v.name)
                    if v.type is not None:
                        _validate_and_normalize_type(
                            v.type, sf, all_types, all_consts, decl_file, const_file, visible_files
                        )

    # Topological sort + cycle check
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    topo: list[Decl] = []

    def deps_of(d: Decl) -> list[Decl]:
        out: list[Decl] = []
        if isinstance(d, (StructDecl, MessageDecl)):
            for f in d.fields:
                if f.kind == "field" and f.type is not None and f.type.resolved is not None:
                    out.append(f.type.resolved)
        elif isinstance(d, UnionDecl):
            for v in d.variants:
                if v.type is not None and v.type.resolved is not None:
                    out.append(v.type.resolved)
        return out

    def visit(d: Decl) -> None:
        st = state.get(d.fqn, 0)
        if st == 2:
            return
        if st == 1:
            raise BistroError(f"Cyclic type dependency involving {d.fqn}", d.loc)
        state[d.fqn] = 1
        for dep in deps_of(d):
            visit(dep)
        state[d.fqn] = 2
        topo.append(d)

    for d in all_types.values():
        visit(d)

    def _max_end_base(t: TypeRef, pos: int) -> int:
        if t.resolved is not None and isinstance(t.resolved, (StructDecl, MessageDecl, UnionDecl)) and t.resolved.max_delta_mod64:
            return pos + t.resolved.max_delta_mod64[pos & 63]
        return pos + base_max_bits(t)

    def _max_end_type(t: TypeRef, pos: int) -> int:
        if t.optional:
            pos += 1
        sp = (1 if t.elem_optional else 0) + (1 if t.sparse else 0)
        if t.array_kind == "bounded":
            assert t.array_size is not None
            pos += t.length_bits(False)
            if type_has_align(t):
                for _ in range(t.array_size):
                    pos = _max_end_base(t, pos + sp)
            else:
                pos += t.array_size * (sp + base_max_bits(t))
            return pos
        if t.array_kind == "fixed":
            assert t.array_size is not None
            if type_has_align(t):
                for _ in range(t.array_size):
                    pos = _max_end_base(t, pos + sp)
            else:
                pos += t.array_size * (sp + base_max_bits(t))
            return pos
        return _max_end_base(t, pos + sp)

    def _zero_end_base(t: TypeRef, pos: int) -> int:
        if t.resolved is not None and isinstance(t.resolved, (StructDecl, MessageDecl)) and t.resolved.zero_delta_mod64:
            return pos + t.resolved.zero_delta_mod64[pos & 63]
        return pos + base_zero_bits(t)

    def _zero_end_type(t: TypeRef, pos: int) -> int:
        if t.optional:
            return pos + 1
        if t.array_kind == "bounded":
            return pos + t.length_bits(False)
        if t.elem_optional or t.sparse:
            return pos + (t.array_size if t.array_kind == "fixed" and t.array_size is not None else 1)
        if t.array_kind == "fixed":
            assert t.array_size is not None
            if type_has_align(t):
                for _ in range(t.array_size):
                    pos = _zero_end_base(t, pos)
                return pos
            return pos + t.array_size * base_zero_bits(t)
        return _zero_end_base(t, pos)

    # Compute zero-ability, zero_bits, maskability, sparse validity, has_align, tag_bits, max_bits, schema_hash
    reachable: dict[str, dict[str, Decl]] = {}
    for d in topo:
        if isinstance(d, (StructDecl, MessageDecl)):
            for f in d.fields:
                if f.kind != "field":
                    continue
                assert f.type is not None
                if f.type.array_kind != "none" and base_max_bits(f.type) == 0:
                    raise BistroError(f"Array element type {f.type.base!r} cannot have 0 wire bits", f.loc)
                if f.type.sparse:
                    base_t = dataclasses.replace(
                        f.type,
                        array_kind="none",
                        array_size=None,
                        array_bound_ref=None,
                        optional=False,
                        elem_optional=False,
                        sparse=False,
                        parenthesized_elem=False,
                    )
                    if not _type_can_be_zero(base_t) or base_zero_bits(base_t) < 2:
                        raise BistroError(
                            f"'sparse' element type in {d.fqn}.{f.name} must be zeroable with >= 2 zero-form bits",
                            f.loc,
                        )
        elif isinstance(d, UnionDecl):
            for v in d.variants:
                if v.type is not None and v.type.array_kind != "none" and base_max_bits(v.type) == 0:
                    raise BistroError(f"Array element type {v.type.base!r} cannot have 0 wire bits", v.loc)

        def _member_can_be_zero(f: Field) -> bool:
            if f.kind in ("bit", "byte"):
                return not f.const_nonzero
            if f.kind != "field":
                return True
            assert f.type is not None
            return _type_can_be_zero(f.type)

        if isinstance(d, StructDecl):
            d.has_align = any(
                f.kind == "align" or (f.kind == "field" and f.type is not None and type_has_align(f.type))
                for f in d.fields
            )
            d.can_be_zero = all(_member_can_be_zero(f) for f in d.fields)
            for f in d.fields:
                if f.kind == "reserved":
                    f.zero_bits = f.reserved_bits
                elif f.kind in ("bit", "byte"):
                    f.zero_bits = 0 if f.const_nonzero else f.const_bits
                elif f.kind == "align":
                    f.zero_bits = 0
                else:
                    assert f.type is not None
                    f.zero_bits = type_zero_bits(f.type) if _type_can_be_zero(f.type) else 0
            max_deltas: list[int] = []
            zero_deltas: list[int] = []
            for s in range(64 if d.has_align else 1):
                p = s
                pz = s
                for f in d.fields:
                    if f.kind == "reserved":
                        p += f.reserved_bits
                        pz += f.reserved_bits
                    elif f.kind in ("bit", "byte"):
                        p += f.const_bits
                        pz += f.const_bits
                    elif f.kind == "align":
                        mask = f.align_bits - 1
                        p += (f.align_bits - (p & mask)) & mask
                        pz += (f.align_bits - (pz & mask)) & mask
                    else:
                        assert f.type is not None
                        p = _max_end_type(f.type, p)
                        if d.can_be_zero:
                            pz = _zero_end_type(f.type, pz)
                max_deltas.append(p - s)
                if d.can_be_zero:
                    zero_deltas.append(pz - s)
            d.max_delta_mod64 = tuple(max_deltas * 64) if len(max_deltas) == 1 else tuple(max_deltas)
            d.max_bits = d.max_delta_mod64[0]
            if d.can_be_zero:
                d.zero_delta_mod64 = tuple(zero_deltas * 64) if len(zero_deltas) == 1 else tuple(zero_deltas)
                d.zero_bits = min(zero_deltas)
            else:
                d.zero_delta_mod64 = ()
                d.zero_bits = 0
        elif isinstance(d, MessageDecl):
            d.has_align = any(
                f.kind == "align" or (f.kind == "field" and f.type is not None and type_has_align(f.type))
                for f in d.fields
            )
            d.can_be_zero = all(_member_can_be_zero(f) for f in d.fields)
            m_idx = 0
            for f in d.fields:
                if f.kind == "reserved":
                    f.zero_bits = f.reserved_bits
                    f.maskable = False
                    f.mask_index = None
                elif f.kind in ("bit", "byte"):
                    f.zero_bits = 0 if f.const_nonzero else f.const_bits
                    f.maskable = False
                    f.mask_index = None
                elif f.kind == "align":
                    f.zero_bits = 0
                    f.maskable = False
                    f.mask_index = None
                else:
                    assert f.type is not None
                    can_z = _type_can_be_zero(f.type)
                    f.zero_bits = type_zero_bits(f.type) if can_z else 0
                    f.maskable = can_z and f.zero_bits >= 2
                    if f.maskable:
                        f.mask_index = m_idx
                        m_idx += 1
                    else:
                        f.mask_index = None
            d.mask_bits = m_idx
            header = 1 if d.mask_bits > 0 else 0
            mask_wire = 0 if d.mask_bits == 1 else d.mask_bits
            max_deltas = []
            zero_deltas = []
            for s in range(64 if d.has_align else 1):
                p = s + header
                pz0 = s + header
                pz1 = s + 1 + mask_wire
                for f in d.fields:
                    if f.kind == "reserved":
                        p += f.reserved_bits
                        pz0 += f.reserved_bits
                        pz1 += f.reserved_bits
                    elif f.kind in ("bit", "byte"):
                        p += f.const_bits
                        pz0 += f.const_bits
                        pz1 += f.const_bits
                    elif f.kind == "align":
                        mask = f.align_bits - 1
                        p += (f.align_bits - (p & mask)) & mask
                        pz0 += (f.align_bits - (pz0 & mask)) & mask
                        pz1 += (f.align_bits - (pz1 & mask)) & mask
                    else:
                        assert f.type is not None
                        p = _max_end_type(f.type, p)
                        if d.can_be_zero:
                            pz0 = _zero_end_type(f.type, pz0)
                            if not f.maskable:
                                pz1 = _zero_end_type(f.type, pz1)
                max_deltas.append(p - s)
                if d.can_be_zero:
                    pz = pz0 if d.mask_bits == 0 else min(pz0, pz1)
                    zero_deltas.append(pz - s)
            d.max_delta_mod64 = tuple(max_deltas * 64) if len(max_deltas) == 1 else tuple(max_deltas)
            d.max_bits = d.max_delta_mod64[0]
            if d.can_be_zero:
                d.zero_delta_mod64 = tuple(zero_deltas * 64) if len(zero_deltas) == 1 else tuple(zero_deltas)
                d.zero_bits = min(zero_deltas)
            else:
                d.zero_delta_mod64 = ()
                d.zero_bits = 0
        elif isinstance(d, UnionDecl):
            d.has_align = any(v.type is not None and type_has_align(v.type) for v in d.variants)
            d.tag_bits = ceil_log2(len(d.variants))
            max_deltas = []
            for s in range(64 if d.has_align else 1):
                p_tag = s + d.tag_bits
                p_end = max((_max_end_type(v.type, p_tag) if v.type else p_tag) for v in d.variants)
                max_deltas.append(p_end - s)
            d.max_delta_mod64 = tuple(max_deltas * 64) if len(max_deltas) == 1 else tuple(max_deltas)
            d.max_bits = d.max_delta_mod64[0]

        if isinstance(d, (StructDecl, MessageDecl, UnionDecl)) and d.max_bits > MAX_PACKET_BITS:
            kind_name = type(d).__name__.removesuffix("Decl")
            raise BistroError(
                f"{kind_name} {d.fqn} max wire size is {max_bytes(d.max_bits)} bytes ({d.max_bits} bits), "
                f"exceeding the {MAX_PACKET_BYTES}-byte ({MAX_PACKET_BITS}-bit) packet limit",
                d.loc,
            )

        closure: dict[str, Decl] = {d.fqn: d}
        for dep in deps_of(d):
            closure.update(reachable[dep.fqn])
        reachable[d.fqn] = closure
        d.schema_hash = fnv1a_32(_compute_canonical_desc(closure).encode("utf-8"))

    canonical = _compute_canonical_desc(all_types)
    schema_hash = fnv1a_32(canonical.encode("utf-8"))
    warnings = _check_naming_warnings(files)

    return CompiledUnit(
        root=root,
        files=files,
        types=all_types,
        topo_order=topo,
        schema_hash=schema_hash,
        canonical_desc=canonical,
        consts=all_consts,
        reachable=reachable,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

VERSION = "1.0.0"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bistroc", description="BISTRO v1 schema compiler")
    ap.add_argument("--version", action="version", version=f"bistroc {VERSION}")
    ap.add_argument("schema", type=Path, help="Input .bistro schema file")
    ap.add_argument("-I", "--include", dest="includes", type=Path, action="append", default=[],
                    help="Additional import search directory")
    ap.add_argument("--cpp-out", type=Path, help="Output directory for C++23 headers")
    ap.add_argument("--csharp-out", type=Path, help="Output directory for C# (.NET 8+) files")
    ap.add_argument("--python-out", type=Path, help="Output directory for Python modules")
    ap.add_argument("--js-out", type=Path, help="Output directory for JavaScript ES modules")
    ap.add_argument("--markdown-out", "--md-out", dest="markdown_out", type=Path,
                    help="Output directory for Markdown documentation")
    ap.add_argument("--print-info", action="store_true", help="Print resolved schema summary and SchemaHash")
    ap.add_argument("--Werror", action="store_true", help="Treat naming warnings as errors")
    ap.add_argument("--clang-format", action="store_true",
                    help="Format generated C++ headers with clang-format (if available)")
    ap.add_argument("--strict-order", action="store_true", default=None,
                    help="Keep struct fields in .bistro schema order (default)")
    ap.add_argument("--pack-layout", action="store_true",
                    help="Reorder C++/C# struct fields by alignment to minimize host padding")
    args = ap.parse_args(argv)
    strict_order = not args.pack_layout

    try:
        unit = compile_schema(args.schema, args.includes)
    except (BistroError, OSError) as exc:
        print(f"bistroc: error: {exc}", file=sys.stderr)
        return 1

    for w in unit.warnings:
        prefix = "error" if args.Werror else "warning"
        print(f"bistroc: {prefix}: {w}", file=sys.stderr)
    if args.Werror and unit.warnings:
        return 1

    if args.print_info:
        print(f"Package:    {unit.root.package}")
        print(f"SchemaHash: 0x{unit.schema_hash:08X}")
        for d in unit.topo_order:
            kind = type(d).__name__.removesuffix("Decl").lower()
            extra = f", mask={d.mask_bits}b" if isinstance(d, MessageDecl) else ""
            print(
                f"  {kind:7s} {d.fqn:32s} hash=0x{d.schema_hash:08X} "
                f"max={d.max_bits}b ({max_bytes(d.max_bits)}B{extra})"
            )

    clang_fmt: str | None = None
    if args.clang_format and args.cpp_out is not None:
        clang_fmt = shutil.which("clang-format")
        if clang_fmt is None:
            print(
                "bistroc: warning: --clang-format requested, but 'clang-format' was not found on PATH; skipping",
                file=sys.stderr,
            )

    targets = [
        (args.cpp_out, "bistroc_generator_cpp"),
        (args.csharp_out, "bistroc_generator_csharp"),
        (args.python_out, "bistroc_generator_python"),
        (args.js_out, "bistroc_generator_js"),
        (args.markdown_out, "bistroc_generator_markdown"),
    ]
    for out_dir, mod_name in targets:
        if out_dir is not None:
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
                gen = importlib.import_module(mod_name)
                if mod_name == "bistroc_generator_cpp":
                    written = gen.generate(unit, out_dir, strict_order=strict_order, clang_format=clang_fmt)
                elif mod_name == "bistroc_generator_csharp":
                    written = gen.generate(unit, out_dir, strict_order=strict_order)
                else:
                    written = gen.generate(unit, out_dir)
            except (BistroError, OSError) as exc:
                print(f"bistroc: error: {exc}", file=sys.stderr)
                return 1
            for p in written:
                print(f"Generated {p}")

    return 0


if __name__ == "__main__":
    sys.modules.setdefault("bistroc", sys.modules[__name__])
    raise SystemExit(main())
