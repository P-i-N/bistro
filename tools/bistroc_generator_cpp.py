"""bistroc_generator_cpp - C++23 header generator (aggregates + compact ROM descriptor tables)."""

from __future__ import annotations

import os
import re
import struct
import subprocess
from collections.abc import Iterable
from pathlib import Path

from bistroc import (
    BistroError,
    CompiledUnit,
    ConstDecl,
    Decl,
    EnumDecl,
    Field,
    FlagsDecl,
    MessageDecl,
    SchemaFile,
    StructDecl,
    TypeRef,
    UnionDecl,
    VARINT_BYTES,
    format_field_comment,
    int_range_host_spec,
    max_bytes,
    pack_const_bit_chunks,
    parse_fixed_prim,
    parse_qnorm_prim,
    write_if_changed,
)

_CPP_KEYWORDS = {
    "alignas", "alignof", "and", "and_eq", "asm", "auto", "bitand", "bitor", "bool", "break",
    "case", "catch", "char", "char8_t", "char16_t", "char32_t", "class", "compl", "concept",
    "const", "consteval", "constexpr", "constinit", "const_cast", "continue", "co_await",
    "co_return", "co_yield", "decltype", "default", "delete", "do", "double", "dynamic_cast",
    "else", "enum", "explicit", "export", "extern", "false", "float", "for", "friend", "goto",
    "if", "inline", "int", "long", "mutable", "namespace", "new", "noexcept", "not", "not_eq",
    "nullptr", "operator", "or", "or_eq", "private", "protected", "public", "register",
    "reinterpret_cast", "requires", "return", "short", "signed", "sizeof", "static",
    "static_assert", "static_cast", "struct", "switch", "template", "this", "thread_local",
    "throw", "true", "try", "typedef", "typeid", "typename", "union", "unsigned", "using",
    "virtual", "void", "volatile", "wchar_t", "while", "xor", "xor_eq",
}
_CPP_UNION_RESERVED = {"Tag", "base_type", "make", "tag_type", "variant_count", "tag", "index", "emplace", "holds", "get_if"}
_CPP_NAMESPACE_RESERVED = {"kSchemaHash", "kUnitFeatures", "detail_tags"}


def _check_cpp_ident(name: str, kind: str, loc) -> None:
    if name in _CPP_KEYWORDS:
        raise BistroError(f"C++ reserved keyword {name!r} cannot be used as {kind}", loc)


def _ns_cpp(pkg: str) -> str:
    return pkg.replace(".", "::")


def _fqn_cpp(d: Decl) -> str:
    return f"::{_ns_cpp(d.package)}::{d.name}"


def _uint_bytes(bits: int) -> int:
    if bits <= 8:
        return 1
    if bits <= 16:
        return 2
    if bits <= 32:
        return 4
    return 8


def _uint_cpp(bits: int) -> str:
    return f"uint{_uint_bytes(bits) * 8}_t"


def _sint_cpp(bits: int) -> str:
    return f"int{_uint_bytes(bits) * 8}_t"


def _enum_cpp_type(d: EnumDecl) -> str:
    return _sint_cpp(d.width) if d.is_signed else _uint_cpp(d.width)


def _cpp_int_lit(val: int, is_signed: bool) -> str:
    if is_signed:
        if val == -(1 << 63):
            return "(-9223372036854775807LL - 1)"
        if val < -(1 << 31) or val > (1 << 31) - 1:
            return f"{val}LL"
        if val == -(1 << 31):
            return "(-2147483647 - 1)"
        return str(val)
    if val > (1 << 32) - 1:
        return f"0x{val:X}ULL"
    if val > (1 << 31) - 1:
        return f"{val}u"
    return str(val)


def _cpp_f32_lit(val: float) -> str:
    bits = struct.unpack("<I", struct.pack("<f", val))[0]
    return f"std::bit_cast<float>(uint32_t{{0x{bits:08X}u}})"


def _cpp_f64_lit(val: float) -> str:
    bits = struct.unpack("<Q", struct.pack("<d", val))[0]
    return f"std::bit_cast<double>(uint64_t{{0x{bits:016X}ULL}})"


def _emit_const_cpp(c: ConstDecl) -> str:
    if c.value < 0:
        return f"inline constexpr int64_t {c.name} = {_cpp_int_lit(c.value, True)};"
    if c.value <= 0xFFFFFFFF:
        return f"inline constexpr uint32_t {c.name} = {c.value}u;"
    return f"inline constexpr uint64_t {c.name} = 0x{c.value:X}ULL;"


def _base_cpp_type(t: TypeRef, cur_pkg: str) -> str:
    if t.resolved is not None:
        return _fqn_cpp(t.resolved)
    b = t.base
    if b == "bool":
        return "bool"
    if b == "float16":
        return "bistro::float16"
    if b in ("float", "fixed") or parse_qnorm_prim(b) is not None:
        return "float"
    if b == "double":
        return "double"
    if b in ("uint16", "uint32", "uint64", "int16", "int32", "int64"):
        return f"{b}_t"
    if b == "int":
        assert t.range_min is not None and t.range_max is not None
        is_s, nbytes = int_range_host_spec(t.range_min, t.range_max)
        return _sint_cpp(nbytes * 8) if is_s else _uint_cpp(nbytes * 8)
    fp = parse_fixed_prim(b)
    if fp:
        kind, w = fp
        return _uint_cpp(w) if kind == "ubits" else _sint_cpp(w)
    raise AssertionError(f"Unhandled C++ base type: {b}")


def _field_cpp_type(t: TypeRef, cur_pkg: str) -> str:
    if t.base == "bytes":
        inner = (
            f"std::array<uint8_t, {t.array_size}>"
            if t.array_kind == "fixed"
            else f"bistro::bytes<{t.array_size}>"
        )
    elif t.base in ("string", "ascii"):
        inner = (
            f"std::array<char, {t.array_size}>"
            if t.array_kind == "fixed"
            else f"bistro::string<{t.array_size}>"
        )
    else:
        elem = _base_cpp_type(t, cur_pkg)
        if t.elem_optional:
            elem = f"bistro::optional<{elem}>"
        if t.array_kind == "fixed":
            inner = f"std::array<{elem}, {t.array_size}>"
        elif t.array_kind == "bounded":
            inner = f"bistro::repeated<{elem}, {t.array_size}>"
        else:
            inner = elem
    return f"bistro::optional<{inner}>" if t.optional else inner


def _base_cpp_align(t: TypeRef, decl_align: dict[str, int]) -> int:
    if t.resolved is not None:
        return decl_align[t.resolved.fqn]
    b = t.base
    if b in ("bool", "bytes", "string", "ascii"):
        return 1
    if b == "float16":
        return 2
    if b in ("float", "fixed") or parse_qnorm_prim(b) is not None:
        return 4
    if b == "double":
        return 8
    if b in VARINT_BYTES:
        return VARINT_BYTES[b]
    if b == "int":
        assert t.range_min is not None and t.range_max is not None
        _, nbytes = int_range_host_spec(t.range_min, t.range_max)
        return nbytes
    fp = parse_fixed_prim(b)
    if fp:
        return _uint_bytes(fp[1])
    raise AssertionError(f"Unhandled C++ base alignment: {b}")


def _field_cpp_align(t: TypeRef, decl_align: dict[str, int]) -> int:
    if t.base in ("bytes", "string", "ascii"):
        return 1
    return _base_cpp_align(t, decl_align)


def _align_up(val: int, align: int) -> int:
    return (val + align - 1) & ~(align - 1)


def _field_cpp_size(t: TypeRef, decl_align: dict[str, int], decl_size: dict[str, int]) -> int:
    ea = _field_cpp_align(t, decl_align)
    if t.base in ("bytes", "string", "ascii"):
        esz = 1
    elif t.resolved is not None:
        esz = decl_size[t.resolved.fqn]
    else:
        esz = ea
    assert t.array_size is not None or t.array_kind == "none"
    stride = _align_up(esz + 1, ea) if t.elem_optional else esz
    if t.array_kind == "fixed":
        inner_sz = stride * (t.array_size or 1)
    elif t.array_kind == "bounded":
        inner_sz = _align_up(stride * (t.array_size or 1) + 1, ea)
    else:
        inner_sz = esz
    if t.optional:
        return _align_up(inner_sz + 1, ea)
    return inner_sz


def _compute_decl_alignments(unit: CompiledUnit, strict_order: bool = True) -> dict[str, int]:
    decl_align: dict[str, int] = {}
    decl_size: dict[str, int] = {}
    for d in unit.topo_order:
        if isinstance(d, (EnumDecl, FlagsDecl)):
            sz = _uint_bytes(d.width)
            decl_align[d.fqn] = sz
            decl_size[d.fqn] = sz
        elif isinstance(d, (StructDecl, MessageDecl)):
            al = max(
                (_field_cpp_align(f.type, decl_align) for f in d.named_fields if f.type is not None),
                default=1,
            )
            decl_align[d.fqn] = al
            if not d.named_fields:
                sz = 1
            else:
                fields = (
                    d.named_fields
                    if strict_order
                    else sorted(d.named_fields, key=lambda f: -_field_cpp_align(f.type, decl_align))  # type: ignore[arg-type]
                )
                off = 0
                for f in fields:
                    assert f.type is not None
                    fa = _field_cpp_align(f.type, decl_align)
                    off = _align_up(off, fa) + _field_cpp_size(f.type, decl_align, decl_size)
                sz = _align_up(off, al)
            if sz > 65535:
                raise BistroError(
                    f"C++ host sizeof({d.fqn}) is {sz} bytes, exceeding the 65535-byte compact descriptor limit",
                    d.loc,
                )
            decl_size[d.fqn] = sz
        elif isinstance(d, UnionDecl):
            al = max(
                (_field_cpp_align(v.type, decl_align) for v in d.variants if v.type is not None),
                default=1,
            )
            decl_align[d.fqn] = al
            payload_sz = max(
                (_field_cpp_size(v.type, decl_align, decl_size) for v in d.variants if v.type is not None),
                default=1,
            )
            sz = _align_up(_align_up(payload_sz, al) + 1, al)
            if sz > 65535:
                raise BistroError(
                    f"C++ host sizeof({d.fqn}) is {sz} bytes, exceeding the 65535-byte compact descriptor limit",
                    d.loc,
                )
            decl_size[d.fqn] = sz
    return decl_align


def _default_init_cpp(t: TypeRef) -> str:
    if t.optional or t.array_kind != "none" or t.resolved is not None:
        return "{}"
    if t.base == "bool":
        return "false"
    if t.base in ("float", "fixed") or parse_qnorm_prim(t.base) is not None:
        return "0.0f"
    if t.base == "double":
        return "0.0"
    if t.base == "float16":
        return "{}"
    return "0"


def _compute_features_for_decls(decls: Iterable[Decl], prefix: str = "") -> str:
    feats: set[str] = set()

    def add_typeref(t: TypeRef) -> None:
        if t.optional:
            feats.add(f"{prefix}FEAT_OPTIONAL")
        if t.elem_optional:
            feats.add(f"{prefix}FEAT_ELEM_OPT")
        if t.sparse:
            feats.add(f"{prefix}FEAT_SPARSE")
        if t.clamped:
            feats.add(f"{prefix}FEAT_CLAMPED")
        if t.truncated:
            feats.add(f"{prefix}FEAT_TRUNCATED")
        if t.array_kind == "fixed":
            feats.add(f"{prefix}FEAT_FIXED")
        elif t.array_kind == "bounded":
            feats.add(f"{prefix}FEAT_BOUNDED")

        if t.base in ("bytes",):
            return
        if t.base == "string":
            feats.add(f"{prefix}FEAT_STRING")
            return
        if t.base == "ascii":
            feats.add(f"{prefix}FEAT_ASCII")
            return

        if t.resolved is not None:
            if isinstance(t.resolved, EnumDecl):
                feats.add(f"{prefix}FEAT_ENUM")
                if t.resolved.is_varint:
                    feats.add(f"{prefix}FEAT_VARSINT" if t.resolved.is_signed else f"{prefix}FEAT_VARUINT")
                elif t.resolved.is_signed:
                    feats.add(f"{prefix}FEAT_SBITS")
                if t.resolved.width > 32:
                    feats.add(f"{prefix}FEAT_BITS64")
            elif isinstance(t.resolved, FlagsDecl):
                feats.add(f"{prefix}FEAT_FLAGS")
                if t.resolved.width > 32:
                    feats.add(f"{prefix}FEAT_BITS64")
            else:
                feats.add(f"{prefix}FEAT_NESTED")
            return

        b = t.base
        if b == "float16":
            feats.add(f"{prefix}FEAT_F16")
        elif b == "float":
            feats.add(f"{prefix}FEAT_F32")
        elif b == "double":
            feats.add(f"{prefix}FEAT_F64")
            feats.add(f"{prefix}FEAT_BITS64")
        elif b == "int":
            feats.add(f"{prefix}FEAT_RANGE")
            assert t.range_min is not None and t.range_max is not None
            _, nbytes = int_range_host_spec(t.range_min, t.range_max)
            if t.range_width > 32 or nbytes > 4:
                feats.add(f"{prefix}FEAT_BITS64")
        elif parse_qnorm_prim(b) is not None:
            feats.add(f"{prefix}FEAT_QNORM")
        elif b == "fixed":
            feats.add(f"{prefix}FEAT_FIXED_PT")
        elif b in VARINT_BYTES:
            feats.add(f"{prefix}FEAT_VARUINT" if b.startswith("u") else f"{prefix}FEAT_VARSINT")
            if VARINT_BYTES[b] > 4:
                feats.add(f"{prefix}FEAT_BITS64")
        else:
            fp = parse_fixed_prim(b)
            if fp:
                kind, w = fp
                if kind == "sbits":
                    feats.add(f"{prefix}FEAT_SBITS")
                if w > 32:
                    feats.add(f"{prefix}FEAT_BITS64")

    for d in decls:
        if isinstance(d, (StructDecl, MessageDecl)):
            if isinstance(d, MessageDecl) and d.mask_bits > 0:
                feats.add(f"{prefix}FEAT_MSG_MASK")
            for f in d.fields:
                if f.kind in ("reserved", "align"):
                    feats.add(f"{prefix}FEAT_PAD_ALIGN")
                    if (f.kind == "reserved" and f.reserved_bits > 32) or (f.kind == "align" and f.align_bits > 32):
                        feats.add(f"{prefix}FEAT_BITS64")
                elif f.kind in ("bit", "byte"):
                    feats.add(f"{prefix}FEAT_CONST_BITS")
                else:
                    assert f.type is not None
                    add_typeref(f.type)
        elif isinstance(d, UnionDecl):
            feats.add(f"{prefix}FEAT_UNION")
            for v in d.variants:
                if v.type is not None:
                    add_typeref(v.type)

    return " | ".join(sorted(feats)) if feats else f"{prefix}FEAT_NONE"


def _field_op_info(
    t: TypeRef,
    maskable: bool,
    sub_map: dict[str, int],
    sub_list: list[str],
    aux_decls: list[str],
) -> tuple[str, str, int, int, int, int]:
    flags: list[str] = []
    if maskable:
        flags.append("detail::FL_MASKABLE")
    if t.optional:
        flags.append("detail::FL_OPTIONAL")
    if t.elem_optional:
        flags.append("detail::FL_ELEM_OPT")
    if t.sparse:
        flags.append("detail::FL_SPARSE")
    if t.clamped:
        flags.append("detail::FL_CLAMPED")
    if t.truncated:
        flags.append("detail::FL_TRUNCATED")

    bound = t.array_size or 0
    sub_idx = 0
    if t.array_kind == "fixed":
        flags.append("detail::FL_FIXED")
    elif t.array_kind == "bounded":
        flags.append("detail::FL_BOUNDED")

    def add_sub(key: str) -> int:
        if key not in sub_map:
            sub_map[key] = len(sub_list)
            sub_list.append(key)
        return sub_map[key]

    if t.base == "bytes":
        base_op, param, esz_hint = "detail::OP_UBITS", 8, 1
    elif t.base == "string":
        base_op, param, esz_hint = "detail::OP_STRING", 8, 1
    elif t.base == "ascii":
        base_op, param, esz_hint = "detail::OP_ASCII", 7, 1
    elif t.resolved is not None:
        fqn = _fqn_cpp(t.resolved)
        if isinstance(t.resolved, EnumDecl):
            esz_hint = _uint_bytes(t.resolved.width)
            if t.resolved.is_varint:
                base_op = "detail::OP_ENUM_VS" if t.resolved.is_signed else "detail::OP_ENUM_VU"
                param = VARINT_BYTES[t.resolved.base_type]
            elif t.resolved.is_signed:
                base_op = "detail::OP_ENUM_S"
                param = t.resolved.width
            else:
                base_op = "detail::OP_ENUM"
                param = t.resolved.width
            sub_idx = add_sub(f"detail::sub_ref{{ .fn = &detail::enum_valid_wrap<{fqn}> }}")
        elif isinstance(t.resolved, FlagsDecl):
            esz_hint = _uint_bytes(t.resolved.width)
            base_op = "detail::OP_FLAGS"
            param = t.resolved.width
            mask_name = f"kFlagsMask_{len(aux_decls)}"
            aux_decls.append(f"  static inline constexpr uint64_t {mask_name} = 0x{t.resolved.valid_mask:X}ULL;")
            sub_idx = add_sub(f"detail::sub_ref{{ .mask_ptr = &{mask_name} }}")
        else:
            base_op, param, esz_hint = "detail::OP_NESTED", 0, 0
            sub_idx = add_sub(f"detail::sub_ref{{ .td = &traits<{fqn}>::desc }}")
    else:
        b = t.base
        if b == "bool":
            base_op, param, esz_hint = "detail::OP_BOOL", 1, 1
        elif b == "float16":
            base_op, param, esz_hint = "detail::OP_F16", 16, 2
        elif b == "float":
            base_op, param, esz_hint = "detail::OP_F32", 32, 4
        elif b == "double":
            base_op, param, esz_hint = "detail::OP_F64", 64, 8
        elif b in VARINT_BYTES:
            base_op = "detail::OP_VARUINT" if b.startswith("u") else "detail::OP_VARSINT"
            param = VARINT_BYTES[b]
            esz_hint = param
        elif b == "int":
            assert t.range_min is not None and t.range_max is not None
            base_op = "detail::OP_RANGE_S" if t.range_signed else "detail::OP_RANGE_U"
            param = t.range_width
            _, esz_hint = int_range_host_spec(t.range_min, t.range_max)
            rname = f"kRange_{len(aux_decls)}"
            if t.range_signed:
                min_expr = _cpp_int_lit(t.range_min, True)
                max_expr = _cpp_int_lit(t.range_max, True)
            else:
                min_expr = f"static_cast<int64_t>({_cpp_int_lit(t.range_min, False)})"
                max_expr = f"static_cast<int64_t>({_cpp_int_lit(t.range_max, False)})"
            span_expr = _cpp_int_lit(t.range_max - t.range_min, False)
            aux_decls.append(
                f"  static inline constexpr detail::range_desc {rname} = {{ {min_expr}, {max_expr}, {span_expr} }};"
            )
            sub_idx = add_sub(f"detail::sub_ref{{ .range = &{rname} }}")
        elif parse_qnorm_prim(b) is not None:
            base_op = "detail::OP_QNORM"
            param = t.qnorm_width
            esz_hint = 4
            qname = f"kQuant_{len(aux_decls)}"
            max_q = (1 << (t.qnorm_width - 1)) - 1 if t.qnorm_symmetric else (1 << t.qnorm_width) - 1
            span_d = t.qnorm_max if t.qnorm_symmetric else (t.qnorm_max - t.qnorm_min)
            qflags = (1 if t.qnorm_symmetric else 0) | (4 if (t.qnorm_min <= 0.0 <= t.qnorm_max) else 0)
            aux_decls.append(
                f"  static inline constexpr detail::quant_desc {qname} = {{ "
                f"{_cpp_f64_lit(t.qnorm_min)}, {_cpp_f64_lit(span_d)}, "
                f"{_cpp_f32_lit(t.qnorm_min)}, {_cpp_f32_lit(t.qnorm_max)}, "
                f"{max_q}u, {t.qnorm_q_zero}u, {qflags}u }};"
            )
            sub_idx = add_sub(f"detail::sub_ref{{ .quant = &{qname} }}")
        elif b == "fixed":
            base_op = "detail::OP_FIXED"
            param = t.fixed_width
            esz_hint = 4
            qname = f"kQuant_{len(aux_decls)}"
            min_f = struct.unpack("<f", struct.pack("<f", t.fixed_min))[0]
            max_f = struct.unpack("<f", struct.pack("<f", t.fixed_max))[0]
            qflags = (2 if t.fixed_exact_zero else 0) | (4 if (t.fixed_min <= 0.0 <= t.fixed_max) else 0)
            aux_decls.append(
                f"  static inline constexpr detail::quant_desc {qname} = {{ "
                f"{_cpp_f64_lit(t.fixed_min)}, {_cpp_f64_lit(t.fixed_step)}, "
                f"{_cpp_f32_lit(min_f)}, {_cpp_f32_lit(max_f)}, "
                f"{t.fixed_steps}u, {t.fixed_q_zero}u, {qflags}u }};"
            )
            sub_idx = add_sub(f"detail::sub_ref{{ .quant = &{qname} }}")
        else:
            fp = parse_fixed_prim(b)
            assert fp is not None
            kind, w = fp
            base_op = "detail::OP_UBITS" if kind == "ubits" else "detail::OP_SBITS"
            param = w
            esz_hint = _uint_bytes(w)

    flags_expr = " | ".join(flags) if flags else "0"
    return base_op, flags_expr, param, sub_idx, esz_hint, bound


def _validate_cpp_file(sf: SchemaFile) -> None:
    for seg in sf.package.split("."):
        _check_cpp_ident(seg, "package segment", sf.package_loc)
        if seg == "detail_tags":
            raise BistroError("C++ reserved identifier 'detail_tags' cannot be used as package segment", sf.package_loc)
    for c in sf.consts:
        _check_cpp_ident(c.name, "const name", c.loc)
        if c.name in _CPP_NAMESPACE_RESERVED or c.name.startswith(("kSchemaHash_", "kUnitFeatures_")):
            raise BistroError(f"C++ reserved identifier {c.name!r} cannot be used as const name", c.loc)
    for d in sf.decls:
        _check_cpp_ident(d.name, "type name", d.loc)
        if d.name in _CPP_NAMESPACE_RESERVED or d.name.startswith(("kSchemaHash_", "kUnitFeatures_")):
            raise BistroError(f"C++ reserved identifier {d.name!r} cannot be used as type name", d.loc)
        if isinstance(d, EnumDecl):
            for it in d.items:
                _check_cpp_ident(it.name, f"enumerator in {d.fqn}", it.loc)
        elif isinstance(d, FlagsDecl):
            for it in d.items:
                _check_cpp_ident(it.name, f"flag in {d.fqn}", it.loc)
        elif isinstance(d, (StructDecl, MessageDecl)):
            for f in d.named_fields:
                _check_cpp_ident(f.name, f"field in {d.fqn}", f.loc)
                if f.name == d.name:
                    raise BistroError(f"C++ field {f.name!r} cannot have the same name as enclosing {d.fqn}", f.loc)
        elif isinstance(d, UnionDecl):
            seen_factories: set[str] = set()
            for v in d.variants:
                _check_cpp_ident(v.name, f"variant in {d.fqn}", v.loc)
                factory = f"make_{v.name}"
                if (
                    v.name in _CPP_UNION_RESERVED
                    or factory in _CPP_UNION_RESERVED
                    or v.name == d.name
                    or factory == d.name
                    or factory in seen_factories
                ):
                    raise BistroError(f"C++ union member collision on {v.name!r} in {d.fqn}", v.loc)
                seen_factories.add(factory)


def _header_rel_path(sf: SchemaFile) -> Path:
    rel = sf.rel_path or Path(sf.path.name)
    return rel.with_name(f"{rel.stem}.bistro.hpp")


def _emit_file(
    unit: CompiledUnit,
    sf: SchemaFile,
    decl_align: dict[str, int],
    strict_order: bool,
) -> str:
    _validate_cpp_file(sf)
    file_decl_fqns = {d.fqn for d in sf.decls}
    ordered_decls = [d for d in unit.topo_order if d.fqn in file_decl_fqns]

    lines: list[str] = [
        "// Generated by bistroc (BISTRO v1). Do not edit.",
        "#pragma once",
        "",
        "#include <array>",
        "#include <bit>",
        "#include <stddef.h>",
        "#include <stdint.h>",
        "#include <bistro/bistro.hpp>",
    ]
    cur_hdr_dir = _header_rel_path(sf).parent
    for imp_path in sf.resolved_imports:
        imp_hdr = _header_rel_path(unit.files[imp_path])
        rel_inc = Path(os.path.relpath(imp_hdr, cur_hdr_dir)).as_posix()
        lines.append(f'#include "{rel_inc}"')

    ns = _ns_cpp(sf.package)
    lines += [
        "",
        f"namespace {ns} {{",
        "",
    ]
    if sf.path == unit.root.path:
        unit_feats = _compute_features_for_decls(unit.topo_order, prefix="bistro::")
        pkg_guard = "BISTRO_UNIT_CONSTS_" + re.sub(r"[^A-Za-z0-9_]", "_", sf.package)
        stem_ident = re.sub(r"[^A-Za-z0-9_]", "_", sf.path.stem)
        lines += [
            f"inline constexpr uint32_t kSchemaHash_{stem_ident} = 0x{unit.schema_hash:08X}u;",
            f"inline constexpr uint32_t kUnitFeatures_{stem_ident} = {unit_feats};",
            f"#ifndef {pkg_guard}",
            f"#define {pkg_guard}",
            f"inline constexpr uint32_t kSchemaHash = 0x{unit.schema_hash:08X}u;",
            f"inline constexpr uint32_t kUnitFeatures = {unit_feats};",
            "#endif",
            "",
        ]

    if sf.consts:
        for c in sf.consts:
            lines.append(_emit_const_cpp(c))
        lines.append("")

    # Emit plain C++23 types
    for d in ordered_decls:
        if isinstance(d, EnumDecl):
            ut = _enum_cpp_type(d)
            lines.append(f"enum class {d.name} : {ut} {{")
            for it in d.items:
                lines.append(f"  {it.name} = {_cpp_int_lit(it.value, d.is_signed)},")
            lines += ["};", ""]
        elif isinstance(d, FlagsDecl):
            ut = _uint_cpp(d.width)
            lines.append(f"// flags {d.name}: {d.width}b, valid_mask = 0x{d.valid_mask:X}")
            lines.append(f"enum class {d.name} : {ut} {{")
            for it in d.items:
                lines.append(f"  {it.name} = static_cast<{ut}>({_cpp_int_lit(1 << it.bit, False)}), // bit {it.bit}")
            lines += [
                "};",
                f"[[nodiscard]] constexpr {d.name} operator|({d.name} a, {d.name} b) noexcept "
                f"{{ return static_cast<{d.name}>(static_cast<{ut}>(static_cast<{ut}>(a) | static_cast<{ut}>(b))); }}",
                f"[[nodiscard]] constexpr {d.name} operator&({d.name} a, {d.name} b) noexcept "
                f"{{ return static_cast<{d.name}>(static_cast<{ut}>(static_cast<{ut}>(a) & static_cast<{ut}>(b))); }}",
                f"[[nodiscard]] constexpr {d.name} operator^({d.name} a, {d.name} b) noexcept "
                f"{{ return static_cast<{d.name}>(static_cast<{ut}>(static_cast<{ut}>(a) ^ static_cast<{ut}>(b))); }}",
                f"[[nodiscard]] constexpr {d.name} operator~({d.name} a) noexcept "
                f"{{ return static_cast<{d.name}>(static_cast<{ut}>(~static_cast<{ut}>(a))); }}",
                f"constexpr {d.name}& operator|=({d.name}& a, {d.name} b) noexcept {{ return a = a | b; }}",
                f"constexpr {d.name}& operator&=({d.name}& a, {d.name} b) noexcept {{ return a = a & b; }}",
                f"constexpr {d.name}& operator^=({d.name}& a, {d.name} b) noexcept {{ return a = a ^ b; }}",
                f"[[nodiscard]] constexpr bool any({d.name} a) noexcept {{ return static_cast<{ut}>(a) != 0; }}",
                f"[[nodiscard]] constexpr bool has({d.name} a, {d.name} flag) noexcept "
                f"{{ return (static_cast<{ut}>(a) & static_cast<{ut}>(flag)) == static_cast<{ut}>(flag); }}",
                "",
            ]
        elif isinstance(d, (StructDecl, MessageDecl)):
            lines.append(f"struct {d.name} {{")
            if strict_order:
                for f in d.fields:
                    cmt = format_field_comment(f)
                    if f.kind != "field":
                        lines.append(f"  // {cmt}")
                    else:
                        assert f.type is not None
                        ct = _field_cpp_type(f.type, sf.package)
                        di = _default_init_cpp(f.type)
                        lines.append(f"  {ct} {f.name} = {di}; // {cmt}")
            else:
                for f in d.fields:
                    if f.kind != "field":
                        lines.append(f"  // {format_field_comment(f)}")
                emit_fields = sorted(
                    d.named_fields,
                    key=lambda f: -_field_cpp_align(f.type, decl_align),  # type: ignore[arg-type]
                )
                for f in emit_fields:
                    assert f.type is not None
                    ct = _field_cpp_type(f.type, sf.package)
                    di = _default_init_cpp(f.type)
                    lines.append(f"  {ct} {f.name} = {di}; // {format_field_comment(f)}")
            lines.append("")
            lines.append(f"  [[nodiscard]] constexpr bool operator==(const {d.name}&) const = default;")
            lines += ["};", ""]
        elif isinstance(d, UnionDecl):
            tag_enum = f"{d.name}_Tag"
            lines.append("namespace detail_tags {")
            lines.append(f"enum class {tag_enum} : uint8_t {{")
            for idx, v in enumerate(d.variants):
                lines.append(f"  {v.name} = {idx},")
            lines.append("};")
            lines.append("} // namespace detail_tags")
            vtypes = [
                "bistro::unit" if v.type is None else _field_cpp_type(v.type, sf.package)
                for v in d.variants
            ]
            base_expr = f"bistro::union_of<detail_tags::{tag_enum}, {', '.join(vtypes)}>"
            lines += [
                f"struct {d.name} : {base_expr} {{",
                f"  using Tag = detail_tags::{tag_enum};",
                f"  using base_type = {base_expr};",
                "  using base_type::base_type;",
                "  using base_type::operator=;",
                "",
                f"  constexpr {d.name}() = default;",
                f"  constexpr {d.name}(const base_type& other) : base_type(other) {{}}",
                f"  constexpr {d.name}(base_type&& other) noexcept : base_type(static_cast<base_type&&>(other)) {{}}",
                "",
                "  template <Tag TVal, typename... Args>",
                f"  [[nodiscard]] static constexpr {d.name} make(Args&&... args) {{",
                f"    return {d.name}(bistro::union_tag<TVal>{{}}, static_cast<Args&&>(args)...);",
                "  }",
            ]
            for v in d.variants:
                if v.type is None:
                    lines.append(
                        f"  [[nodiscard]] static constexpr {d.name} make_{v.name}() noexcept "
                        f"{{ return {d.name}(bistro::union_tag<Tag::{v.name}>{{}}); }}"
                    )
                else:
                    vt = _field_cpp_type(v.type, sf.package)
                    lines.append(
                        f"  [[nodiscard]] static constexpr {d.name} make_{v.name}(const {vt}& val) "
                        f"{{ return {d.name}(bistro::union_tag<Tag::{v.name}>{{}}, val); }}"
                    )
                    lines.append(
                        f"  [[nodiscard]] static constexpr {d.name} make_{v.name}({vt}&& val) "
                        f"{{ return {d.name}(bistro::union_tag<Tag::{v.name}>{{}}, static_cast<{vt}&&>(val)); }}"
                    )
            lines += ["};", ""]

    lines += [f"}} // namespace {ns}", "", "namespace bistro {", ""]

    # Emit bistro::enum_traits / bistro::traits specializations with compact ROM tables
    for d in ordered_decls:
        fqn = _fqn_cpp(d)
        if isinstance(d, EnumDecl):
            ut = _enum_cpp_type(d)
            cases = " ".join(
                f"case {_cpp_int_lit(it.value, d.is_signed)}:" for it in sorted(d.items, key=lambda x: x.value)
            )
            lines += [
                "template <>",
                f"struct enum_traits<{fqn}> {{",
                f"  static constexpr uint32_t schema_hash = 0x{d.schema_hash:08X}u;",
                f"  static constexpr size_t bit_width = {d.width};",
                f"  static constexpr bool is_valid({ut} raw) noexcept {{",
                "    switch (raw) {",
                f"      {cases} return true;",
                "      default: return false;",
                "    }",
                "  }",
                "};",
                "",
            ]
        elif isinstance(d, (StructDecl, MessageDecl)):
            is_msg = isinstance(d, MessageDecl)
            tk = "detail::TK_MESSAGE" if is_msg else "detail::TK_STRUCT"
            has_al = "true" if d.has_align else "false"
            mask_bits = d.mask_bits if is_msg else 0
            cbz = "true" if d.can_be_zero else "false"
            mbytes = max_bytes(d.max_bits)
            own_feats = _compute_features_for_decls(unit.reachable[d.fqn].values())

            sub_map: dict[str, int] = {}
            sub_list: list[str] = []
            aux_decls: list[str] = []
            flines: list[str] = []
            for f in d.fields:
                if f.kind == "reserved":
                    flines.append(
                        f"    {{ detail::OP_RESERVED, 0, {f.reserved_bits}, 0, 0, 0, 0 }},"
                    )
                elif f.kind == "align":
                    flines.append(
                        f"    {{ detail::OP_ALIGN, 0, {f.align_bits}, 0, 0, 0, 0 }},"
                    )
                elif f.kind in ("bit", "byte"):
                    for w, val24 in pack_const_bit_chunks(f, 24):
                        b0 = val24 & 0xFF
                        b1 = (val24 >> 8) & 0xFF
                        b2 = (val24 >> 16) & 0xFF
                        flines.append(
                            f"    {{ detail::OP_CONST_BITS, 0, {w}, 0x{b0:02X}u, 0x{b1:02X}u, 0x{b2:02X}u, 0 }},"
                        )
                else:
                    assert f.type is not None
                    op_e, fl_e, param, sidx, esz_h, bnd = _field_op_info(
                        f.type, f.maskable if is_msg else False, sub_map, sub_list, aux_decls
                    )
                    flines.append(
                        f"    {{ {op_e}, static_cast<uint8_t>({fl_e}), {param}, {sidx}, {bnd}, {esz_h}, "
                        f"static_cast<uint16_t>(offsetof({fqn}, {f.name})) }},"
                    )

            lines += [
                "template <>",
                f"struct traits<{fqn}> {{",
                f"  static_assert(sizeof({fqn}) <= 65535, "
                '"bistro: type exceeds 65535-byte compact descriptor limit");',
                f"  static constexpr uint32_t schema_hash = 0x{d.schema_hash:08X}u;",
                f"  static constexpr bool is_message = {'true' if is_msg else 'false'};",
                f"  static constexpr bool can_be_zero = {cbz};",
                f"  static constexpr size_t mask_bits = {mask_bits};",
                f"  static constexpr size_t max_bits = {d.max_bits};",
                f"  static constexpr size_t max_bytes = {mbytes};",
                f"  static constexpr uint32_t own_features = {own_feats};",
                "#ifdef BISTRO_FEATURES",
                "  static constexpr uint32_t features = BISTRO_FEATURES;",
                "  static_assert((features & own_features) == own_features, "
                '"bistro: BISTRO_FEATURES is missing flags required by this type");',
                "#else",
                "  static constexpr uint32_t features = own_features;",
                "#endif",
            ]
            lines.extend(aux_decls)
            if flines:
                lines.append("  static inline constexpr detail::field_desc fields[] = {")
                lines.extend(flines)
                lines.append("  };")
                fptr = "fields"
            else:
                fptr = "nullptr"

            if sub_list:
                lines.append("  static inline constexpr detail::sub_ref subs[] = {")
                for s in sub_list:
                    lines.append(f"    {s},")
                lines.append("  };")
                sptr = "subs"
            else:
                sptr = "nullptr"

            lines += [
                f"  static inline constexpr detail::type_desc desc = {{ "
                f"detail::pack_type_kind({tk}, {has_al}, {cbz}, alignof({fqn})), {mask_bits}, {len(flines)}, {mbytes}, "
                f"static_cast<uint16_t>(sizeof({fqn})), "
                f"{d.zero_bits}, {fptr}, {sptr} }};",
                "};",
                "",
            ]
        elif isinstance(d, UnionDecl):
            mbytes = max_bytes(d.max_bits)
            own_feats = _compute_features_for_decls(unit.reachable[d.fqn].values())
            has_al = "true" if d.has_align else "false"
            sub_map = {}
            sub_list = []
            aux_decls = []
            flines = []
            for v in d.variants:
                if v.type is None:
                    flines.append("    { detail::OP_UNIT, 0, 0, 0, 0, 0, 0 },")
                else:
                    op_e, fl_e, param, sidx, esz_h, bnd = _field_op_info(
                        v.type, False, sub_map, sub_list, aux_decls
                    )
                    flines.append(
                        f"    {{ {op_e}, static_cast<uint8_t>({fl_e}), {param}, {sidx}, {bnd}, {esz_h}, 0 }},"
                    )

            lines += [
                "template <>",
                f"struct traits<{fqn}> {{",
                f"  static_assert(sizeof({fqn}) <= 65535, "
                '"bistro: type exceeds 65535-byte compact descriptor limit");',
                f"  static constexpr uint32_t schema_hash = 0x{d.schema_hash:08X}u;",
                "  static constexpr bool is_union = true;",
                f"  static constexpr size_t tag_bits = {d.tag_bits};",
                f"  static constexpr size_t max_bits = {d.max_bits};",
                f"  static constexpr size_t max_bytes = {mbytes};",
                f"  using tag_type = {fqn}::Tag;",
                f"  static constexpr uint32_t own_features = {own_feats};",
                "#ifdef BISTRO_FEATURES",
                "  static constexpr uint32_t features = BISTRO_FEATURES;",
                "  static_assert((features & own_features) == own_features, "
                '"bistro: BISTRO_FEATURES is missing flags required by this type");',
                "#else",
                "  static constexpr uint32_t features = own_features;",
                "#endif",
            ]
            lines.extend(aux_decls)
            lines += [
                "  static inline constexpr detail::field_desc fields[] = {",
                *flines,
                "  };",
            ]
            if sub_list:
                lines.append("  static inline constexpr detail::sub_ref subs[] = {")
                for s in sub_list:
                    lines.append(f"    {s},")
                lines.append("  };")
                sptr = "subs"
            else:
                sptr = "nullptr"

            lines += [
                f"  static inline constexpr detail::type_desc desc = {{ "
                f"detail::pack_type_kind(detail::TK_UNION, {has_al}, false, alignof({fqn})), {d.tag_bits}, {len(d.variants)}, {mbytes}, "
                f"static_cast<uint16_t>(sizeof({fqn})), "
                f"detail::union_access::tag_offset<{fqn}::base_type>(), fields, {sptr} }};",
                "};",
                "",
            ]

    lines += ["} // namespace bistro", ""]
    return "\n".join(lines)


def generate(
    unit: CompiledUnit,
    out_dir: Path,
    *,
    strict_order: bool = True,
    clang_format: str | None = None,
) -> list[Path]:
    decl_align = _compute_decl_alignments(unit, strict_order=strict_order)
    written: list[Path] = []
    for sf in unit.files.values():
        out_path = out_dir / _header_rel_path(sf)
        content = _emit_file(unit, sf, decl_align, strict_order)
        if clang_format is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = out_path.parent / f".{out_path.name}.fmt.{os.getpid()}"
            try:
                tmp_path.write_text(content, encoding="utf-8")
                res = subprocess.run([clang_format, "-i", str(tmp_path)], check=False)
                if res.returncode != 0:
                    raise BistroError(f"clang-format failed with exit code {res.returncode}")
                content = tmp_path.read_text(encoding="utf-8")
            finally:
                tmp_path.unlink(missing_ok=True)
        write_if_changed(out_path, content)
        written.append(out_path)
    return written
