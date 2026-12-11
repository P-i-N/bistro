"""bistroc_generator_cpp - C++23 header generator (aggregates + compact ROM descriptor tables)."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from bistroc import (
    BistroError,
    CompiledUnit,
    ConstDecl,
    Decl,
    EnumDecl,
    MessageDecl,
    SchemaFile,
    StructDecl,
    TypeRef,
    UnionDecl,
    VARINT_BYTES,
    max_bytes,
    parse_fixed_prim,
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
_CPP_UNION_RESERVED = {"Tag", "base_type", "make"}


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
        return f"{val}ULL"
    if val > (1 << 31) - 1:
        return f"{val}u"
    return str(val)


def _emit_const_cpp(c: ConstDecl) -> str:
    if c.value < 0:
        return f"inline constexpr int64_t {c.name} = {_cpp_int_lit(c.value, True)};"
    if c.value <= 0xFFFFFFFF:
        return f"inline constexpr uint32_t {c.name} = {c.value}u;"
    return f"inline constexpr uint64_t {c.name} = {c.value}ULL;"


def _base_cpp_type(t: TypeRef, cur_pkg: str) -> str:
    if t.resolved is not None:
        return t.resolved.name if t.resolved.package == cur_pkg else _fqn_cpp(t.resolved)
    b = t.base
    if b == "bool":
        return "bool"
    if b == "float16":
        return "bistro::float16"
    if b == "float":
        return "float"
    if b == "double":
        return "double"
    if b in ("uint16", "uint32", "uint64", "int16", "int32", "int64"):
        return f"{b}_t"
    fp = parse_fixed_prim(b)
    if fp:
        kind, w = fp
        if kind == "ubits":
            return _uint_cpp(w)
        if kind == "sbits":
            return _sint_cpp(w)
        if kind in ("unorm", "snorm"):
            return "float"
    raise AssertionError(f"Unhandled C++ base type: {b}")


def _field_cpp_type(t: TypeRef, cur_pkg: str) -> str:
    if t.base == "bytes":
        inner = (
            f"std::array<uint8_t, {t.array_size}>"
            if t.array_kind == "fixed"
            else f"bistro::bytes<{t.array_size}>"
        )
    else:
        elem = _base_cpp_type(t, cur_pkg)
        if t.array_kind == "fixed":
            inner = f"std::array<{elem}, {t.array_size}>"
        elif t.array_kind == "bounded":
            inner = f"bistro::repeated<{elem}, {t.array_size}>"
        else:
            inner = elem
    return f"bistro::optional<{inner}>" if t.optional else inner


def _count_align(cap: int) -> int:
    if cap <= 255:
        return 1
    if cap <= 65535:
        return 2
    return 8


def _base_cpp_align(t: TypeRef, decl_align: dict[str, int]) -> int:
    if t.resolved is not None:
        return decl_align[t.resolved.fqn]
    b = t.base
    if b in ("bool", "bytes"):
        return 1
    if b == "float16":
        return 2
    if b == "float":
        return 4
    if b == "double":
        return 8
    if b in VARINT_BYTES:
        return VARINT_BYTES[b]
    fp = parse_fixed_prim(b)
    if fp:
        kind, w = fp
        if kind in ("ubits", "sbits"):
            return _uint_bytes(w)
        if kind in ("unorm", "snorm"):
            return 4
    raise AssertionError(f"Unhandled C++ base alignment: {b}")


def _field_cpp_align(t: TypeRef, decl_align: dict[str, int]) -> int:
    if t.base == "bytes":
        assert t.array_size is not None
        return 1 if t.array_kind == "fixed" else _count_align(t.array_size)
    elem_a = _base_cpp_align(t, decl_align)
    if t.array_kind == "bounded":
        assert t.array_size is not None
        return max(elem_a, _count_align(t.array_size))
    return elem_a


def _compute_decl_alignments(unit: CompiledUnit) -> dict[str, int]:
    decl_align: dict[str, int] = {}
    for d in unit.topo_order:
        if isinstance(d, EnumDecl):
            decl_align[d.fqn] = _uint_bytes(d.width)
        elif isinstance(d, (StructDecl, MessageDecl)):
            decl_align[d.fqn] = max((_field_cpp_align(f.type, decl_align) for f in d.fields), default=1)
        elif isinstance(d, UnionDecl):
            decl_align[d.fqn] = max(
                (_field_cpp_align(v.type, decl_align) for v in d.variants if v.type is not None),
                default=1,
            )
    return decl_align


def _default_init_cpp(t: TypeRef) -> str:
    if t.optional or t.array_kind != "none" or t.resolved is not None:
        return "{}"
    if t.base == "bool":
        return "false"
    if t.base in ("float", "double") or (parse_fixed_prim(t.base) or ("", 0))[0] in ("unorm", "snorm"):
        return "0.0f" if t.base != "double" else "0.0"
    if t.base == "float16":
        return "{}"
    return "0"


def _compute_features_for_decls(decls: Iterable[Decl], prefix: str = "") -> str:
    feats: set[str] = set()

    def add_typeref(t: TypeRef) -> None:
        if t.optional:
            feats.add(f"{prefix}FEAT_OPTIONAL")
        if t.base == "bytes":
            feats.add(f"{prefix}FEAT_FIXED" if t.array_kind == "fixed" else f"{prefix}FEAT_BOUNDED")
            return
        if t.array_kind == "fixed":
            feats.add(f"{prefix}FEAT_FIXED")
        elif t.array_kind == "bounded":
            feats.add(f"{prefix}FEAT_BOUNDED")

        if t.resolved is not None:
            if isinstance(t.resolved, EnumDecl):
                feats.add(f"{prefix}FEAT_ENUM")
                if t.resolved.is_varint:
                    feats.add(f"{prefix}FEAT_VARSINT" if t.resolved.is_signed else f"{prefix}FEAT_VARUINT")
                elif t.resolved.is_signed:
                    feats.add(f"{prefix}FEAT_SBITS")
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
                elif kind == "unorm":
                    feats.add(f"{prefix}FEAT_UNORM")
                elif kind == "snorm":
                    feats.add(f"{prefix}FEAT_SNORM")
                if w > 32:
                    feats.add(f"{prefix}FEAT_BITS64")

    for d in decls:
        if isinstance(d, MessageDecl):
            if d.mask_bits > 0:
                feats.add(f"{prefix}FEAT_MSG_MASK")
                if d.mask_bits > 32:
                    feats.add(f"{prefix}FEAT_BITS64")
            for f in d.fields:
                add_typeref(f.type)
        elif isinstance(d, StructDecl):
            for f in d.fields:
                add_typeref(f.type)
        elif isinstance(d, UnionDecl):
            feats.add(f"{prefix}FEAT_UNION")
            for v in d.variants:
                if v.type is not None:
                    add_typeref(v.type)

    return " | ".join(sorted(feats)) if feats else f"{prefix}FEAT_NONE"


def _field_op_info(
    t: TypeRef, maskable: bool, sub_map: dict[str, int], sub_list: list[str]
) -> tuple[str, int, int, int, int]:
    flags: list[str] = []
    if maskable:
        flags.append("detail::FL_MASKABLE")
    if t.optional:
        flags.append("detail::FL_OPTIONAL")

    bound = t.array_size or 0
    sub_idx = 0
    if t.base == "bytes":
        base_op = "detail::OP_UBITS"
        flags.append("detail::FL_FIXED" if t.array_kind == "fixed" else "detail::FL_BOUNDED")
        param = 8
        esz_hint = 1
    else:
        if t.array_kind == "fixed":
            flags.append("detail::FL_FIXED")
        elif t.array_kind == "bounded":
            flags.append("detail::FL_BOUNDED")

        if t.resolved is not None:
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
                key = f"detail::sub_ref{{ .fn = &detail::enum_valid_wrap<{fqn}> }}"
            else:
                base_op = "detail::OP_NESTED"
                param = 0
                esz_hint = 0
                key = f"detail::sub_ref{{ .td = &traits<{fqn}>::desc }}"
            if key not in sub_map:
                sub_map[key] = len(sub_list)
                sub_list.append(key)
            sub_idx = sub_map[key]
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
            else:
                fp = parse_fixed_prim(b)
                assert fp is not None
                kind, w = fp
                base_op = {
                    "ubits": "detail::OP_UBITS",
                    "sbits": "detail::OP_SBITS",
                    "unorm": "detail::OP_UNORM",
                    "snorm": "detail::OP_SNORM",
                }[kind]
                param = w
                esz_hint = 4 if kind in ("unorm", "snorm") else _uint_bytes(w)

    return " | ".join([base_op, *flags]), param, sub_idx, esz_hint, bound


def _validate_cpp_file(sf: SchemaFile) -> None:
    for seg in sf.package.split("."):
        _check_cpp_ident(seg, "package segment", sf.package_loc)
    for c in sf.consts:
        _check_cpp_ident(c.name, "const name", c.loc)
    for d in sf.decls:
        _check_cpp_ident(d.name, "type name", d.loc)
        if isinstance(d, EnumDecl):
            for it in d.items:
                _check_cpp_ident(it.name, f"enumerator in {d.fqn}", it.loc)
        elif isinstance(d, (StructDecl, MessageDecl)):
            for f in d.fields:
                _check_cpp_ident(f.name, f"field in {d.fqn}", f.loc)
        elif isinstance(d, UnionDecl):
            for v in d.variants:
                _check_cpp_ident(v.name, f"variant in {d.fqn}", v.loc)
                if v.name in _CPP_UNION_RESERVED or f"make_{v.name}" in _CPP_UNION_RESERVED:
                    raise BistroError(f"C++ union member collision on {v.name!r} in {d.fqn}", v.loc)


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
        lines += [
            f"inline constexpr uint32_t kSchemaHash = 0x{unit.schema_hash:08X}u;",
            f"inline constexpr uint32_t kUnitFeatures = {unit_feats};",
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
        elif isinstance(d, (StructDecl, MessageDecl)):
            lines.append(f"struct {d.name} {{")
            emit_fields = (
                d.fields
                if strict_order
                else sorted(d.fields, key=lambda f: -_field_cpp_align(f.type, decl_align))
            )
            for f in emit_fields:
                ct = _field_cpp_type(f.type, sf.package)
                di = _default_init_cpp(f.type)
                lines.append(f"  {ct} {f.name} = {di};")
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
            mask_bits = d.mask_bits if is_msg else 0
            cbz = "true" if d.can_be_zero else "false"
            zbits_sat = min(d.zero_bits, 65535)
            own_feats = _compute_features_for_decls(unit.reachable[d.fqn].values())

            sub_map: dict[str, int] = {}
            sub_list: list[str] = []
            flines: list[str] = []
            for f in d.fields:
                op_e, param, sidx, esz_h, bnd = _field_op_info(
                    f.type, f.maskable if is_msg else False, sub_map, sub_list
                )
                flines.append(
                    f"    {{ static_cast<uint8_t>({op_e}), {param}, {sidx}, {esz_h}, "
                    f"static_cast<uint16_t>(offsetof({fqn}, {f.name})), {bnd} }},"
                )

            lines += [
                "template <>",
                f"struct traits<{fqn}> {{",
                f"  static_assert(sizeof({fqn}) <= UINT16_MAX, "
                '"bistro: type exceeds 65535-byte compact descriptor limit");',
                f"  static constexpr uint32_t schema_hash = 0x{d.schema_hash:08X}u;",
                f"  static constexpr bool is_message = {'true' if is_msg else 'false'};",
                f"  static constexpr bool can_be_zero = {cbz};",
                f"  static constexpr size_t mask_bits = {mask_bits};",
                f"  static constexpr size_t max_bits = {d.max_bits};",
                f"  static constexpr size_t max_bytes = {max_bytes(d.max_bits)};",
                f"  static constexpr uint32_t own_features = {own_feats};",
                "#ifdef BISTRO_FEATURES",
                "  static constexpr uint32_t features = BISTRO_FEATURES;",
                "#else",
                "  static constexpr uint32_t features = own_features;",
                "#endif",
            ]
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
                f"{tk}, {mask_bits}, {len(d.fields)}, detail::pack_align_flags(alignof({fqn}), {cbz}), "
                f"static_cast<uint16_t>(sizeof({fqn})), {zbits_sat}, {fptr}, {sptr} }};",
                "};",
                "",
            ]
        elif isinstance(d, UnionDecl):
            own_feats = _compute_features_for_decls(unit.reachable[d.fqn].values())
            sub_map = {}
            sub_list = []
            flines = []
            for v in d.variants:
                if v.type is None:
                    flines.append("    { detail::OP_UNIT, 0, 0, 0, 0, 0 },")
                else:
                    op_e, param, sidx, esz_h, bnd = _field_op_info(v.type, False, sub_map, sub_list)
                    flines.append(f"    {{ static_cast<uint8_t>({op_e}), {param}, {sidx}, {esz_h}, 0, {bnd} }},")

            lines += [
                "template <>",
                f"struct traits<{fqn}> {{",
                f"  static_assert(sizeof({fqn}) <= UINT16_MAX, "
                '"bistro: type exceeds 65535-byte compact descriptor limit");',
                f"  static constexpr uint32_t schema_hash = 0x{d.schema_hash:08X}u;",
                "  static constexpr bool is_union = true;",
                f"  static constexpr size_t tag_bits = {d.tag_bits};",
                f"  static constexpr size_t max_bits = {d.max_bits};",
                f"  static constexpr size_t max_bytes = {max_bytes(d.max_bits)};",
                f"  using tag_type = {fqn}::Tag;",
                f"  static constexpr uint32_t own_features = {own_feats};",
                "#ifdef BISTRO_FEATURES",
                "  static constexpr uint32_t features = BISTRO_FEATURES;",
                "#else",
                "  static constexpr uint32_t features = own_features;",
                "#endif",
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
                f"detail::TK_UNION, {d.tag_bits}, {len(d.variants)}, detail::pack_align_flags(alignof({fqn}), false), "
                f"static_cast<uint16_t>(sizeof({fqn})), detail::union_access::tag_offset<{fqn}::base_type>(), fields, {sptr} }};",
                "};",
                "",
            ]

    lines += ["} // namespace bistro", ""]
    return "\n".join(lines)


def generate(unit: CompiledUnit, out_dir: Path, *, strict_order: bool = False) -> list[Path]:
    decl_align = _compute_decl_alignments(unit)
    written: list[Path] = []
    for sf in unit.files.values():
        out_path = out_dir / _header_rel_path(sf)
        write_if_changed(out_path, _emit_file(unit, sf, decl_align, strict_order))
        written.append(out_path)
    return written
