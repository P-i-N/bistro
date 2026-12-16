"""bistroc_generator_csharp - C# (.NET 8+, zero-alloc Span<byte>) generator."""

from __future__ import annotations

import dataclasses
import struct
from pathlib import Path

from bistroc import (
    BistroError,
    CompiledUnit,
    ConstDecl,
    Decl,
    EnumDecl,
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

_CS_RESERVED_MEMBERS = {
    "MaxBits",
    "MaxBytes",
    "SchemaHash",
    "IsZero",
    "MeasureBits",
    "MeasureEndBit",
    "SelectMode",
    "WriteTo",
    "ReadFrom",
    "Encode",
    "Decode",
    "Equals",
    "GetHashCode",
    "ToString",
    "GetType",
    "ReferenceEquals",
}

_CS_KEYWORDS = {
    "abstract", "as", "base", "bool", "break", "byte", "case", "catch", "char", "checked",
    "class", "const", "continue", "decimal", "default", "delegate", "do", "double", "else",
    "enum", "event", "explicit", "extern", "false", "finally", "fixed", "float", "for",
    "foreach", "goto", "if", "implicit", "in", "int", "interface", "internal", "is", "lock",
    "long", "namespace", "new", "null", "object", "operator", "out", "override", "params",
    "private", "protected", "public", "readonly", "ref", "return", "sbyte", "sealed", "short",
    "sizeof", "stackalloc", "static", "string", "struct", "switch", "this", "throw", "true",
    "try", "typeof", "uint", "ulong", "unchecked", "unsafe", "ushort", "using", "virtual",
    "void", "volatile", "while",
}


def _pascal_part(part: str) -> str:
    if not part:
        return ""
    if part.isupper():
        return part[0].upper() + part[1:].lower()
    return part[0].upper() + part[1:]


def _pascal(name: str) -> str:
    if "_" in name:
        return "".join(_pascal_part(p) for p in name.split("_") if p)
    return _pascal_part(name)


def _pascal_checked(name: str, kind: str, loc=None) -> str:
    p = _pascal(name)
    if not p or p[0].isdigit():
        raise BistroError(f"Identifier {name!r} maps to invalid C# PascalCase identifier {p!r} in {kind}", loc)
    return p


def _ns_cs(pkg: str, loc=None) -> str:
    parts = []
    for p in pkg.split("."):
        pp = _pascal_checked(p, f"package {pkg!r}", loc)
        parts.append(pp)
    return ".".join(parts)


def _fqn_full_cs(d: Decl) -> str:
    return f"global::{_ns_cs(d.package)}.{_pascal(d.name)}"


def _fqn_cs(d: Decl, cur_pkg: str, nested_names: set[str] | None = None) -> str:
    cs_name = _pascal(d.name)
    if d.package == cur_pkg and (nested_names is None or cs_name not in nested_names):
        return cs_name
    return f"global::{_ns_cs(d.package)}.{cs_name}"


def _uint_bytes(bits: int) -> int:
    if bits <= 8:
        return 1
    if bits <= 16:
        return 2
    if bits <= 32:
        return 4
    return 8


def _uint_cs(bits: int) -> str:
    if bits <= 8:
        return "byte"
    if bits <= 16:
        return "ushort"
    if bits <= 32:
        return "uint"
    return "ulong"


def _sint_cs(bits: int) -> str:
    if bits <= 8:
        return "sbyte"
    if bits <= 16:
        return "short"
    if bits <= 32:
        return "int"
    return "long"


def _enum_cs_type(d: EnumDecl) -> str:
    return _sint_cs(d.width) if d.is_signed else _uint_cs(d.width)


def _cs_int_lit(val: int, is_signed: bool) -> str:
    if not is_signed and val > (1 << 63) - 1:
        return f"{val}UL"
    if is_signed and val == -(1 << 63):
        return "long.MinValue"
    return str(val)


def _cs_long_lit(val: int) -> str:
    if val == -(1 << 63):
        return "long.MinValue"
    return f"{val}L"


def _cs_f32_expr(val: float) -> str:
    bits = struct.unpack("<I", struct.pack("<f", val))[0]
    return f"global::System.BitConverter.UInt32BitsToSingle(0x{bits:08X}u)"


def _cs_f64_expr(val: float) -> str:
    bits = struct.unpack("<Q", struct.pack("<d", val))[0]
    return f"global::System.BitConverter.UInt64BitsToDouble(0x{bits:016X}UL)"


def _emit_const_cs(c: ConstDecl) -> str:
    pname = _pascal(c.name)
    v = c.value
    if -2147483648 <= v <= 2147483647:
        return f"    public const int {pname} = {v};"
    if 0 <= v <= 0xFFFFFFFF:
        return f"    public const uint {pname} = {v}u;"
    if v < 0:
        return f"    public const long {pname} = {_cs_int_lit(v, True)};"
    return f"    public const ulong {pname} = {v}UL;"


def _base_cs_type(t: TypeRef, cur_pkg: str, *, full_qual: bool = False, nested_names: set[str] | None = None) -> str:
    if t.resolved is not None:
        return _fqn_full_cs(t.resolved) if full_qual else _fqn_cs(t.resolved, cur_pkg, nested_names)
    b = t.base
    if b == "bool":
        return "bool"
    if b in ("bytes", "string", "ascii"):
        return "byte"
    if b == "float16":
        return "global::System.Half"
    if b in ("float", "fixed") or parse_qnorm_prim(b) is not None:
        return "float"
    if b == "double":
        return "double"
    if b == "uint16":
        return "ushort"
    if b == "uint32":
        return "uint"
    if b == "uint64":
        return "ulong"
    if b == "int16":
        return "short"
    if b == "int32":
        return "int"
    if b == "int64":
        return "long"
    if b == "int":
        assert t.range_min is not None and t.range_max is not None
        is_s, nbytes = int_range_host_spec(t.range_min, t.range_max)
        return _sint_cs(nbytes * 8) if is_s else _uint_cs(nbytes * 8)
    fp = parse_fixed_prim(b)
    if fp:
        kind, w = fp
        return _uint_cs(w) if kind == "ubits" else _sint_cs(w)
    raise AssertionError(f"Unhandled C# base type: {b}")


def _base_cs_align(t: TypeRef, decl_align: dict[str, int]) -> int:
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
    raise AssertionError(f"Unhandled C# base alignment: {b}")


def _field_cs_align(t: TypeRef, decl_align: dict[str, int]) -> int:
    if t.base in ("bytes", "string", "ascii"):
        return 1
    return _base_cs_align(t, decl_align)


def _compute_decl_alignments(unit: CompiledUnit) -> dict[str, int]:
    decl_align: dict[str, int] = {}
    for d in unit.topo_order:
        if isinstance(d, (EnumDecl, FlagsDecl)):
            decl_align[d.fqn] = _uint_bytes(d.width)
        elif isinstance(d, (StructDecl, MessageDecl)):
            decl_align[d.fqn] = max(
                (_field_cs_align(f.type, decl_align) for f in d.named_fields if f.type is not None),
                default=1,
            )
        elif isinstance(d, UnionDecl):
            decl_align[d.fqn] = max(
                (_field_cs_align(v.type, decl_align) for v in d.variants if v.type is not None),
                default=1,
            )
    return decl_align


def _buf_name(field_name: str) -> str:
    return f"{_pascal(field_name)}Buf"


def _elem_cs_type(
    t: TypeRef, cur_pkg: str, *, full_qual: bool = False, nested_names: set[str] | None = None
) -> str:
    base_t = _base_cs_type(t, cur_pkg, full_qual=full_qual, nested_names=nested_names)
    return f"{base_t}?" if t.elem_optional else base_t


def _field_cs_type(
    t: TypeRef, field_name: str, cur_pkg: str, *, full_qual: bool = False, nested_names: set[str] | None = None
) -> str:
    if t.base == "bytes":
        inner = _buf_name(field_name) if t.array_kind == "fixed" else f"global::Bistro.BistroBytes<{_buf_name(field_name)}>"
    elif t.base in ("string", "ascii"):
        inner = _buf_name(field_name) if t.array_kind == "fixed" else f"global::Bistro.BistroString<{_buf_name(field_name)}>"
    elif t.array_kind == "fixed":
        inner = _buf_name(field_name)
    elif t.array_kind == "bounded":
        inner = f"global::Bistro.BistroRepeated<{_elem_cs_type(t, cur_pkg, full_qual=full_qual, nested_names=nested_names)}, {_buf_name(field_name)}>"
    else:
        inner = _base_cs_type(t, cur_pkg, full_qual=full_qual, nested_names=nested_names)
    return f"{inner}?" if t.optional else inner


def _qnorm_args_cs(t: TypeRef) -> str:
    max_q = (1 << (t.qnorm_width - 1)) - 1 if t.qnorm_symmetric else (1 << t.qnorm_width) - 1
    span_d = t.qnorm_max if t.qnorm_symmetric else (t.qnorm_max - t.qnorm_min)
    sym = "true" if t.qnorm_symmetric else "false"
    return (
        f"{t.qnorm_width}, {_cs_f64_expr(t.qnorm_min)}, {_cs_f64_expr(span_d)}, "
        f"{_cs_f32_expr(t.qnorm_min)}, {_cs_f32_expr(t.qnorm_max)}, {max_q}u, {sym}"
    )


def _fixed_args_cs(t: TypeRef) -> tuple[str, str, str, str]:
    min_f = struct.unpack("<f", struct.pack("<f", t.fixed_min))[0]
    max_f = struct.unpack("<f", struct.pack("<f", t.fixed_max))[0]
    return (
        f"{_cs_f64_expr(t.fixed_min)}, {_cs_f64_expr(t.fixed_step)}, "
        f"{_cs_f32_expr(min_f)}, {_cs_f32_expr(max_f)}",
        f"{t.fixed_steps}u",
        "true" if t.fixed_exact_zero else "false",
        f"{t.fixed_q_zero}u",
    )


def _is_zero_base(t: TypeRef, expr: str) -> str:
    if t.resolved is not None:
        if isinstance(t.resolved, (EnumDecl, FlagsDecl)):
            return f"({expr} == 0)"
        if isinstance(t.resolved, UnionDecl):
            return "false"
        return f"{expr}.IsZero()"
    b = t.base
    if b == "bool":
        return f"!{expr}"
    if b == "float16":
        return f"({expr} == global::System.Half.Zero)"
    if b == "ascii":
        return "false"
    if b == "int":
        assert t.range_min is not None and t.range_max is not None
        if not (t.range_min <= 0 <= t.range_max):
            return "false"
        if t.clamped and t.range_signed:
            return f"(global::System.Math.Clamp((long){expr}, {_cs_long_lit(t.range_min)}, {_cs_long_lit(t.range_max)}) == 0L)"
        return f"({expr} == 0)"
    if parse_qnorm_prim(b) is not None:
        cbz = "true" if t.qnorm_exact_zero else "false"
        cl = "true" if t.clamped else "false"
        return f"global::Bistro.BitCodec.IsZeroQNorm({expr}, {_qnorm_args_cs(t)}, {t.qnorm_q_zero}u, {cbz}, {cl})"
    if b == "fixed":
        f_args, steps_u, _, qz_u = _fixed_args_cs(t)
        cbz = "true" if t.fixed_exact_zero else "false"
        cl = "true" if t.clamped else "false"
        return f"global::Bistro.BitCodec.IsZeroFixed({expr}, {f_args}, {steps_u}, {qz_u}, {cbz}, {cl})"
    return f"({expr} == 0)"


def _emit_is_zero_var(t: TypeRef, expr: str, var_name: str, lines: list[str], ind: str) -> None:
    if t.optional:
        lines.append(f"{ind}bool {var_name} = !{expr}.HasValue;")
        return
    if t.array_kind == "bounded":
        lines.append(f"{ind}bool {var_name} = {expr}.Count == 0;")
        return
    if t.array_kind == "fixed":
        if t.base == "ascii":
            lines.append(f"{ind}bool {var_name} = false;")
            return
        assert t.array_size is not None
        elem_zero = f"!{expr}[_i].HasValue" if t.elem_optional else _is_zero_base(t, f"{expr}[_i]")
        lines += [
            f"{ind}bool {var_name} = true;",
            f"{ind}for (int _i = 0; _i < {t.array_size}; _i++) {{",
            f"{ind}    if (!({elem_zero})) {{ {var_name} = false; break; }}",
            f"{ind}}}",
        ]
        return
    lines.append(f"{ind}bool {var_name} = {_is_zero_base(t, expr)};")


def _measure_base(t: TypeRef, expr: str, bit_pos_var: str) -> str:
    if t.resolved is not None:
        if isinstance(t.resolved, EnumDecl):
            if t.resolved.is_varint:
                nb = VARINT_BYTES[t.resolved.base_type]
                if t.resolved.is_signed:
                    return f"global::Bistro.BitCodec.MeasureVarSInt((long){expr}, {nb})"
                return f"global::Bistro.BitCodec.MeasureVarUInt((ulong){expr}, {nb})"
            return str(t.resolved.width)
        if isinstance(t.resolved, FlagsDecl):
            return str(t.resolved.width)
        return f"{expr}.MeasureBits({bit_pos_var})"
    b = t.base
    if b == "bool":
        return "1"
    if b == "float16":
        return "16"
    if b == "float":
        return "32"
    if b == "double":
        return "64"
    if b == "int":
        return str(t.range_width)
    if b == "fixed":
        return str(t.fixed_width)
    if parse_qnorm_prim(b) is not None:
        return str(t.qnorm_width)
    if b in VARINT_BYTES:
        nb = VARINT_BYTES[b]
        if b.startswith("u"):
            return f"global::Bistro.BitCodec.MeasureVarUInt({expr}, {nb})"
        return f"global::Bistro.BitCodec.MeasureVarSInt({expr}, {nb})"
    fp = parse_fixed_prim(b)
    if fp:
        return str(fp[1])
    raise AssertionError(f"Unhandled C# measure base: {b}")


def _bounded_len_exprs(t: TypeRef, masked_var: str | None) -> tuple[str, str]:
    l0 = t.length_bits(False)
    l1 = t.length_bits(True)
    if masked_var is None:
        return str(l0), "0"
    if masked_var == "true":
        return str(l1), "1"
    lb_expr = str(l0) if l0 == l1 else f"({masked_var} ? {l1} : {l0})"
    off_expr = f"({masked_var} ? 1 : 0)"
    return lb_expr, off_expr


def _emit_measure_elem(t: TypeRef, expr: str, lines: list[str], ind: str, pos_var: str) -> None:
    if t.elem_optional:
        lines.append(f"{ind}{pos_var} += 1;")
        lines.append(f"{ind}if ({expr}.HasValue) {{")
        lines.append(f"{ind}    var _ev = {expr}.GetValueOrDefault();")
        inner = dataclasses.replace(t, elem_optional=False)
        _emit_measure_elem(inner, "_ev", lines, ind + "    ", pos_var)
        lines.append(f"{ind}}}")
        return
    if t.sparse:
        lines.append(f"{ind}{pos_var} += 1;")
        lines.append(f"{ind}if (!({_is_zero_base(t, expr)})) {pos_var} += {_measure_base(t, expr, pos_var)};")
        return
    lines.append(f"{ind}{pos_var} += {_measure_base(t, expr, pos_var)};")


def _emit_measure_field(
    t: TypeRef, expr: str, masked_var: str | None, lines: list[str], ind: str, pos_var: str, uid: int = 0
) -> None:
    if t.optional:
        opt_var = f"_opt{uid}"
        lines.append(f"{ind}{pos_var} += 1;")
        lines.append(f"{ind}if ({expr}.HasValue) {{")
        lines.append(f"{ind}    var {opt_var} = {expr}.GetValueOrDefault();")
        inner = dataclasses.replace(t, optional=False)
        _emit_measure_field(inner, opt_var, None, lines, ind + "    ", pos_var, uid + 1)
        lines.append(f"{ind}}}")
        return

    if t.base in ("bytes", "string"):
        assert t.array_size is not None
        if t.array_kind == "fixed":
            lines.append(f"{ind}{pos_var} += {t.array_size * 8};")
        else:
            lb_expr, _ = _bounded_len_exprs(t, masked_var)
            if t.base == "string" and t.truncated:
                lines += [
                    f"{ind}if ((uint){expr}.Count <= {t.array_size}u) {{",
                    f"{ind}    var _sp = {expr}.AsReadOnlySpan();",
                    f"{ind}    int _n = _sp.Length;",
                    f"{ind}    if (_n > {t.array_size}) {{ int _cut = {t.array_size}; while (_cut > 0 && (_sp[_cut] & 0xC0) == 0x80) _cut--; _n = _cut; }}",
                    f"{ind}    {pos_var} += {lb_expr} + _n * 8;",
                    f"{ind}}}",
                ]
            else:
                lines.append(f"{ind}{pos_var} += {lb_expr} + {expr}.Count * 8;")
        return

    if t.base == "ascii":
        assert t.array_size is not None
        if t.array_kind == "fixed":
            lines.append(f"{ind}{pos_var} += {t.array_size * 7};")
        else:
            lb_expr, _ = _bounded_len_exprs(t, masked_var)
            lines += [
                f"{ind}{{",
                f"{ind}    int _cnt = (uint){expr}.Count <= {t.array_size}u ? {expr}.Count : {t.array_size};",
                f"{ind}    var _sp = {expr}.AsWritableSpan().Slice(0, _cnt);",
            ]
            if t.truncated:
                lines.append(
                    f"{ind}    if (_sp.Length > {t.array_size}) {{ int _cut = {t.array_size}; while (_cut > 0 && (_sp[_cut] & 0xC0) == 0x80) _cut--; _sp = _sp.Slice(0, _cut); }}"
                )
            lines += [
                f"{ind}    int _cps = global::Bistro.BitCodec.TryCountUtf8Codepoints(_sp, out int _c) ? _c : _sp.Length;",
                f"{ind}    {pos_var} += {lb_expr} + _cps * 7;",
                f"{ind}}}",
            ]
        return

    if t.array_kind == "bounded":
        assert t.array_size is not None
        lb_expr, _ = _bounded_len_exprs(t, masked_var)
        lines.append(f"{ind}{pos_var} += {lb_expr};")
        lines.append(f"{ind}if ((uint){expr}.Count <= {t.array_size}u) {{")
        lines.append(f"{ind}    var _sp = {expr}.AsReadOnlySpan();")
        if t.truncated:
            lines.append(f"{ind}    int _lim = _sp.Length <= {t.array_size} ? _sp.Length : {t.array_size};")
            lines.append(f"{ind}    for (int _i = 0; _i < _lim; _i++) {{")
            _emit_measure_elem(t, "_sp[_i]", lines, ind + "        ", pos_var)
            lines.append(f"{ind}    }}")
        else:
            lines.append(f"{ind}    for (int _i = 0; _i < _sp.Length; _i++) {{")
            _emit_measure_elem(t, "_sp[_i]", lines, ind + "        ", pos_var)
            lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return

    if t.array_kind == "fixed":
        assert t.array_size is not None
        lines.append(f"{ind}for (int _i = 0; _i < {t.array_size}; _i++) {{")
        _emit_measure_elem(t, f"{expr}[_i]", lines, ind + "    ", pos_var)
        lines.append(f"{ind}}}")
        return

    _emit_measure_elem(t, expr, lines, ind, pos_var)


def _emit_write_base(t: TypeRef, expr: str, cur_pkg: str, lines: list[str], ind: str) -> None:
    cl = "true" if t.clamped else "false"
    if t.resolved is not None:
        if isinstance(t.resolved, EnumDecl):
            fn = f"{_fqn_full_cs(t.resolved)}Ext.IsValid"
            lines.append(f"{ind}if (!{fn}({expr})) return BistroError.OutOfRange;")
            if t.resolved.is_varint:
                nb = VARINT_BYTES[t.resolved.base_type]
                if t.resolved.is_signed:
                    lines.append(f"{ind}if ((_err = w.WriteVarSInt((long){expr}, {nb})) != BistroError.Ok) return _err;")
                else:
                    lines.append(f"{ind}if ((_err = w.WriteVarUInt((ulong){expr}, {nb})) != BistroError.Ok) return _err;")
            elif t.resolved.is_signed:
                lines.append(f"{ind}if ((_err = w.WriteSBits((long){expr}, {t.resolved.width})) != BistroError.Ok) return _err;")
            else:
                lines.append(f"{ind}if ((_err = w.WriteUBits((ulong){expr}, {t.resolved.width})) != BistroError.Ok) return _err;")
        elif isinstance(t.resolved, FlagsDecl):
            fn = f"{_fqn_full_cs(t.resolved)}Ext.IsValid"
            lines.append(f"{ind}if (!{fn}({expr})) return BistroError.OutOfRange;")
            lines.append(f"{ind}if ((_err = w.WriteUBits((ulong){expr}, {t.resolved.width})) != BistroError.Ok) return _err;")
        else:
            lines.append(f"{ind}if ((_err = {expr}.WriteTo(ref w)) != BistroError.Ok) return _err;")
        return
    b = t.base
    if b == "bool":
        lines.append(f"{ind}if ((_err = w.WriteBool({expr})) != BistroError.Ok) return _err;")
    elif b == "float16":
        lines.append(f"{ind}if ((_err = w.WriteFloat16({expr})) != BistroError.Ok) return _err;")
    elif b == "float":
        lines.append(f"{ind}if ((_err = w.WriteFloat32({expr})) != BistroError.Ok) return _err;")
    elif b == "double":
        lines.append(f"{ind}if ((_err = w.WriteFloat64({expr})) != BistroError.Ok) return _err;")
    elif b == "int":
        assert t.range_min is not None and t.range_max is not None
        if t.range_signed:
            lines.append(
                f"{ind}if ((_err = w.WriteRangeS((long){expr}, {_cs_long_lit(t.range_min)}, "
                f"{_cs_long_lit(t.range_max)}, {t.range_width}, {cl})) != BistroError.Ok) return _err;"
            )
        else:
            lines.append(
                f"{ind}if ((_err = w.WriteRangeU((ulong){expr}, {t.range_min}UL, "
                f"{t.range_max}UL, {t.range_width}, {cl})) != BistroError.Ok) return _err;"
            )
    elif parse_qnorm_prim(b) is not None:
        lines.append(f"{ind}if ((_err = w.WriteQNorm({expr}, {_qnorm_args_cs(t)}, {cl})) != BistroError.Ok) return _err;")
    elif b == "fixed":
        f_args, steps_u, _, _ = _fixed_args_cs(t)
        lines.append(
            f"{ind}if ((_err = w.WriteFixed({expr}, {t.fixed_width}, {f_args}, {steps_u}, {cl})) != BistroError.Ok) return _err;"
        )
    elif b in VARINT_BYTES:
        nb = VARINT_BYTES[b]
        if b.startswith("u"):
            lines.append(f"{ind}if ((_err = w.WriteVarUInt({expr}, {nb})) != BistroError.Ok) return _err;")
        else:
            lines.append(f"{ind}if ((_err = w.WriteVarSInt({expr}, {nb})) != BistroError.Ok) return _err;")
    else:
        fp = parse_fixed_prim(b)
        assert fp is not None
        kind, w = fp
        if kind == "ubits":
            lines.append(f"{ind}if ((_err = w.WriteUBits({expr}, {w}, {cl})) != BistroError.Ok) return _err;")
        else:
            lines.append(f"{ind}if ((_err = w.WriteSBits({expr}, {w}, {cl})) != BistroError.Ok) return _err;")


def _emit_write_elem(t: TypeRef, expr: str, cur_pkg: str, lines: list[str], ind: str) -> None:
    if t.elem_optional:
        lines.append(f"{ind}if ((_err = w.WriteBool({expr}.HasValue)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}if ({expr}.HasValue) {{")
        lines.append(f"{ind}    var _ev = {expr}.GetValueOrDefault();")
        inner = dataclasses.replace(t, elem_optional=False)
        _emit_write_elem(inner, "_ev", cur_pkg, lines, ind + "    ")
        lines.append(f"{ind}}}")
        return
    if t.sparse:
        lines.append(f"{ind}if ({_is_zero_base(t, expr)}) {{")
        lines.append(f"{ind}    if ((_err = w.WriteBool(false)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}}} else {{")
        lines.append(f"{ind}    if ((_err = w.WriteBool(true)) != BistroError.Ok) return _err;")
        _emit_write_base(t, expr, cur_pkg, lines, ind + "    ")
        lines.append(f"{ind}}}")
        return
    _emit_write_base(t, expr, cur_pkg, lines, ind)


def _emit_write_field(
    t: TypeRef, expr: str, masked_var: str | None, cur_pkg: str, lines: list[str], ind: str, uid: int = 0
) -> None:
    if t.optional:
        opt_var = f"_opt{uid}"
        lines.append(f"{ind}if ((_err = w.WriteBool({expr}.HasValue)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}if ({expr}.HasValue) {{")
        lines.append(f"{ind}    var {opt_var} = {expr}.GetValueOrDefault();")
        inner = dataclasses.replace(t, optional=False)
        _emit_write_field(inner, opt_var, None, cur_pkg, lines, ind + "    ", uid + 1)
        lines.append(f"{ind}}}")
        return

    if t.base == "bytes":
        assert t.array_size is not None
        if t.array_kind == "fixed":
            lines.append(
                f"{ind}if ((_err = w.WriteBytes({expr}.AsReadOnlySpan(), {t.array_size}, 0, {t.array_size})) != BistroError.Ok) return _err;"
            )
        else:
            lb_expr, off_expr = _bounded_len_exprs(t, masked_var)
            lines.append(f"{ind}if ((uint){expr}.Count > {t.array_size}u) return BistroError.OutOfRange;")
            sl = f".Slice(0, global::System.Math.Min({expr}.Count, {t.array_size}))" if t.truncated else ""
            lines.append(
                f"{ind}if ((_err = w.WriteBytes({expr}.AsReadOnlySpan(){sl}, {t.array_size}, {lb_expr}, {off_expr})) != BistroError.Ok) return _err;"
            )
        return

    if t.base == "string":
        assert t.array_size is not None
        tr = "true" if t.truncated else "false"
        if t.array_kind == "fixed":
            lines.append(
                f"{ind}if ((_err = w.WriteUtf8String({expr}.AsReadOnlySpan(), {t.array_size}, 0, {t.array_size}, false)) != BistroError.Ok) return _err;"
            )
        else:
            lb_expr, off_expr = _bounded_len_exprs(t, masked_var)
            lines.append(f"{ind}if ((uint){expr}.Count > {t.array_size}u) return BistroError.OutOfRange;")
            lines.append(
                f"{ind}if ((_err = w.WriteUtf8String({expr}.AsReadOnlySpan(), {t.array_size}, {lb_expr}, {off_expr}, {tr})) != BistroError.Ok) return _err;"
            )
        return

    if t.base == "ascii":
        assert t.array_size is not None
        cl = "true" if t.clamped else "false"
        tr = "true" if t.truncated else "false"
        if t.array_kind == "fixed":
            lines.append(
                f"{ind}if ((_err = w.WriteAsciiString({expr}.AsReadOnlySpan(), {t.array_size}, 0, {t.array_size}, true, {cl}, false)) != BistroError.Ok) return _err;"
            )
        else:
            lb_expr, off_expr = _bounded_len_exprs(t, masked_var)
            lines.append(f"{ind}if ((uint){expr}.Count > {t.array_size}u) return BistroError.OutOfRange;")
            lines.append(
                f"{ind}if ((_err = w.WriteAsciiString({expr}.AsReadOnlySpan(), {t.array_size}, {lb_expr}, {off_expr}, false, {cl}, {tr})) != BistroError.Ok) return _err;"
            )
        return

    if t.array_kind == "bounded":
        assert t.array_size is not None
        lb_expr, off_expr = _bounded_len_exprs(t, masked_var)
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    if ((uint){expr}.Count > {t.array_size}u) return BistroError.OutOfRange;")
        lines.append(f"{ind}    var _sp = {expr}.AsReadOnlySpan();")
        if t.truncated:
            lines.append(f"{ind}    if (_sp.Length > {t.array_size}) _sp = _sp.Slice(0, {t.array_size});")
        lines.append(f"{ind}    int _off = {off_expr};")
        lines.append(f"{ind}    int _lb = {lb_expr};")
        lines.append(f"{ind}    if (_sp.Length < _off || _sp.Length > {t.array_size}) return BistroError.OutOfRange;")
        lines.append(f"{ind}    if (_lb > 0 && (_err = w.WriteUBits((ulong)(_sp.Length - _off), _lb)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}    for (int _i = 0; _i < _sp.Length; _i++) {{")
        _emit_write_elem(t, "_sp[_i]", cur_pkg, lines, ind + "        ")
        lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return

    if t.array_kind == "fixed":
        assert t.array_size is not None
        lines.append(f"{ind}for (int _i = 0; _i < {t.array_size}; _i++) {{")
        _emit_write_elem(t, f"{expr}[_i]", cur_pkg, lines, ind + "    ")
        lines.append(f"{ind}}}")
        return

    _emit_write_elem(t, expr, cur_pkg, lines, ind)


def _emit_read_base(t: TypeRef, target: str, cur_pkg: str, lines: list[str], ind: str) -> None:
    if t.resolved is not None:
        fqn = _fqn_full_cs(t.resolved)
        if isinstance(t.resolved, EnumDecl):
            lines.append(f"{ind}{{")
            if t.resolved.is_varint:
                nb = VARINT_BYTES[t.resolved.base_type]
                if t.resolved.is_signed:
                    lines.append(f"{ind}    if ((_err = r.ReadVarSInt({nb}, out long _ev)) != BistroError.Ok) return _err;")
                else:
                    lines.append(f"{ind}    if ((_err = r.ReadVarUInt({nb}, out ulong _ev)) != BistroError.Ok) return _err;")
            elif t.resolved.is_signed:
                lines.append(f"{ind}    if ((_err = r.ReadSBits({t.resolved.width}, out long _ev)) != BistroError.Ok) return _err;")
            else:
                lines.append(f"{ind}    if ((_err = r.ReadUBits({t.resolved.width}, out ulong _ev)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    {target} = ({fqn})_ev;")
            lines.append(f"{ind}    if (!{fqn}Ext.IsValid({target})) return BistroError.InvalidEnum;")
            lines.append(f"{ind}}}")
        elif isinstance(t.resolved, FlagsDecl):
            lines.append(f"{ind}{{")
            lines.append(f"{ind}    if ((_err = r.ReadUBits({t.resolved.width}, out ulong _fv)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    {target} = ({fqn})_fv;")
            lines.append(f"{ind}    if (!{fqn}Ext.IsValid({target})) return BistroError.OutOfRange;")
            lines.append(f"{ind}}}")
        else:
            lines.append(f"{ind}if ((_err = {fqn}.ReadFrom(ref r, out {target})) != BistroError.Ok) return _err;")
        return
    b = t.base
    if b == "bool":
        lines.append(f"{ind}if ((_err = r.ReadBool(out {target})) != BistroError.Ok) return _err;")
    elif b == "float16":
        lines.append(f"{ind}if ((_err = r.ReadFloat16(out {target})) != BistroError.Ok) return _err;")
    elif b == "float":
        lines.append(f"{ind}if ((_err = r.ReadFloat32(out {target})) != BistroError.Ok) return _err;")
    elif b == "double":
        lines.append(f"{ind}if ((_err = r.ReadFloat64(out {target})) != BistroError.Ok) return _err;")
    elif b == "int":
        assert t.range_min is not None and t.range_max is not None
        ct = _base_cs_type(t, cur_pkg)
        span = t.range_max - t.range_min
        lines.append(f"{ind}{{")
        if t.range_signed:
            lines.append(
                f"{ind}    if ((_err = r.ReadRangeS({_cs_long_lit(t.range_min)}, {span}UL, {t.range_width}, out long _rv)) != BistroError.Ok) return _err;"
            )
            lines.append(f"{ind}    {target} = ({ct})_rv;")
        else:
            lines.append(
                f"{ind}    if ((_err = r.ReadRangeU({t.range_min}UL, {span}UL, {t.range_width}, out ulong _rv)) != BistroError.Ok) return _err;"
            )
            lines.append(f"{ind}    {target} = ({ct})_rv;")
        lines.append(f"{ind}}}")
    elif parse_qnorm_prim(b) is not None:
        ex_z = "true" if t.qnorm_exact_zero else "false"
        lines.append(
            f"{ind}if ((_err = r.ReadQNorm({_qnorm_args_cs(t)}, {ex_z}, {t.qnorm_q_zero}u, out {target})) != BistroError.Ok) return _err;"
        )
    elif b == "fixed":
        f_args, steps_u, ex_z, qz_u = _fixed_args_cs(t)
        lines.append(
            f"{ind}if ((_err = r.ReadFixed({f_args}, {t.fixed_width}, {steps_u}, {ex_z}, {qz_u}, out {target})) != BistroError.Ok) return _err;"
        )
    elif b in VARINT_BYTES:
        nb = VARINT_BYTES[b]
        ct = _base_cs_type(t, cur_pkg)
        lines.append(f"{ind}{{")
        if b.startswith("u"):
            lines.append(f"{ind}    if ((_err = r.ReadVarUInt({nb}, out ulong _vu)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    {target} = ({ct})_vu;")
        else:
            lines.append(f"{ind}    if ((_err = r.ReadVarSInt({nb}, out long _vs)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    {target} = ({ct})_vs;")
        lines.append(f"{ind}}}")
    else:
        fp = parse_fixed_prim(b)
        assert fp is not None
        kind, w = fp
        ct = _base_cs_type(t, cur_pkg)
        if kind == "ubits":
            lines.append(f"{ind}{{")
            lines.append(f"{ind}    if ((_err = r.ReadUBits({w}, out ulong _u)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    {target} = ({ct})_u;")
            lines.append(f"{ind}}}")
        else:
            lines.append(f"{ind}{{")
            lines.append(f"{ind}    if ((_err = r.ReadSBits({w}, out long _s)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    {target} = ({ct})_s;")
            lines.append(f"{ind}}}")


def _emit_read_elem(t: TypeRef, target: str, cur_pkg: str, lines: list[str], ind: str) -> None:
    if t.elem_optional:
        base_t = _base_cs_type(t, cur_pkg, full_qual=True)
        inner = dataclasses.replace(t, elem_optional=False)
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    if ((_err = r.ReadBool(out bool _ehas)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}    if (_ehas) {{")
        lines.append(f"{ind}        {base_t} _etmp = default;")
        _emit_read_elem(inner, "_etmp", cur_pkg, lines, ind + "        ")
        lines.append(f"{ind}        {target} = _etmp;")
        lines.append(f"{ind}    }} else {{")
        lines.append(f"{ind}        {target} = null;")
        lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return
    if t.sparse:
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    if ((_err = r.ReadBool(out bool _nz)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}    if (_nz) {{")
        _emit_read_base(t, target, cur_pkg, lines, ind + "        ")
        lines.append(f"{ind}    }} else {{")
        lines.append(f"{ind}        {target} = default;")
        lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return
    _emit_read_base(t, target, cur_pkg, lines, ind)


def _emit_read_field(
    t: TypeRef, field_name: str, target: str, masked_var: str | None, cur_pkg: str, lines: list[str], ind: str
) -> None:
    if t.optional:
        inner = dataclasses.replace(t, optional=False)
        inner_t = _field_cs_type(inner, field_name, cur_pkg, full_qual=True)
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    if ((_err = r.ReadBool(out bool _has)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}    if (_has) {{")
        lines.append(f"{ind}        {inner_t} _tmp = default;")
        _emit_read_field(inner, field_name, "_tmp", None, cur_pkg, lines, ind + "        ")
        lines.append(f"{ind}        {target} = _tmp;")
        lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return

    if t.base in ("bytes", "string", "ascii"):
        assert t.array_size is not None
        fn_map = {"bytes": "ReadBytes", "string": "ReadUtf8String", "ascii": "ReadAsciiString"}
        fn = fn_map[t.base]
        if t.array_kind == "fixed":
            lines.append(
                f"{ind}if ((_err = r.{fn}({target}.AsSpan(), {t.array_size}, 0, {t.array_size}, out _)) != BistroError.Ok) return _err;"
            )
        else:
            lb_expr, off_expr = _bounded_len_exprs(t, masked_var)
            lines += [
                f"{ind}{{",
                f"{ind}    if ((_err = r.{fn}({target}.AsWritableSpan(), {t.array_size}, {lb_expr}, {off_expr}, out int _bcnt)) != BistroError.Ok) return _err;",
                f"{ind}    {target}.Count = _bcnt;",
                f"{ind}}}",
            ]
        return

    if t.array_kind == "bounded":
        assert t.array_size is not None
        lb_expr, off_expr = _bounded_len_exprs(t, masked_var)
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    int _lb = {lb_expr};")
        lines.append(f"{ind}    ulong _rl = 0;")
        lines.append(f"{ind}    if (_lb > 0 && (_err = r.ReadUBits(_lb, out _rl)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}    int _len = (int)_rl + {off_expr};")
        lines.append(f"{ind}    if (_len > {t.array_size}) return BistroError.InvalidLength;")
        lines.append(f"{ind}    {target}.Count = _len;")
        lines.append(f"{ind}    var _wsp = {target}.AsWritableSpan();")
        lines.append(f"{ind}    for (int _i = 0; _i < _len; _i++) {{")
        _emit_read_elem(t, "_wsp[_i]", cur_pkg, lines, ind + "        ")
        lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return

    if t.array_kind == "fixed":
        assert t.array_size is not None
        lines.append(f"{ind}for (int _i = 0; _i < {t.array_size}; _i++) {{")
        _emit_read_elem(t, f"{target}[_i]", cur_pkg, lines, ind + "    ")
        lines.append(f"{ind}}}")
        return

    _emit_read_elem(t, target, cur_pkg, lines, ind)


def _field_eq_cs(t: TypeRef, lhs: str, rhs: str) -> str:
    uses_eq = t.array_kind != "none" or (
        (t.resolved is not None and not isinstance(t.resolved, (EnumDecl, FlagsDecl)))
        or (t.resolved is None and (t.base in ("float16", "float", "double", "fixed") or parse_qnorm_prim(t.base) is not None))
    )
    if not uses_eq:
        return f"({lhs} == {rhs})"
    if t.optional:
        return f"({lhs}.HasValue == {rhs}.HasValue && (!{lhs}.HasValue || {lhs}.GetValueOrDefault().Equals({rhs}.GetValueOrDefault())))"
    return f"{lhs}.Equals({rhs})"


def _check_cs_members(d: Decl, raw_names: list[tuple[str, bool]]) -> None:
    seen: set[str] = set(_CS_RESERVED_MEMBERS)
    seen.add(_pascal_checked(d.name, f"type {d.fqn}", d.loc))
    is_union = isinstance(d, UnionDecl)
    if is_union:
        seen.update({"Tag", "Kind", "Variants"})
    for rname, is_array in raw_names:
        pname = _pascal_checked(rname, f"member in {d.fqn}", d.loc)
        if pname in seen:
            raise BistroError(f"C# PascalCase member collision on {pname!r} in {d.fqn}", d.loc)
        seen.add(pname)
        if is_union:
            fname = f"From{pname}"
            if fname in seen:
                raise BistroError(f"C# union factory collision on {fname!r} in {d.fqn}", d.loc)
            seen.add(fname)
        if is_array:
            bname = _buf_name(rname)
            if bname in seen:
                raise BistroError(f"C# buffer struct collision on {bname!r} in {d.fqn}", d.loc)
            seen.add(bname)


def _emit_inline_buffers(fields: list[tuple[str, TypeRef]], cur_pkg: str, lines: list[str], nested_names: set[str] | None = None) -> None:
    for fname, t in fields:
        if t.array_kind != "none":
            assert t.array_size is not None
            bname = _buf_name(fname)
            elem_t = _elem_cs_type(t, cur_pkg, nested_names=nested_names)
            lines += [
                f"    [InlineArray({t.array_size})]",
                f"    public struct {bname} : IEquatable<{bname}>",
                "    {",
                f"        private {elem_t} _e0;",
                f"        [UnscopedRef] public Span<{elem_t}> AsSpan() => MemoryMarshal.CreateSpan(ref _e0, {t.array_size});",
                f"        [UnscopedRef] public readonly ReadOnlySpan<{elem_t}> AsReadOnlySpan() => MemoryMarshal.CreateReadOnlySpan(ref Unsafe.AsRef(in _e0), {t.array_size});",
                f"        public readonly bool Equals({bname} other) => AsReadOnlySpan().SequenceEqual(other.AsReadOnlySpan());",
                f"        public override readonly bool Equals(object? obj) => obj is {bname} other && Equals(other);",
                "        public override readonly int GetHashCode() { var _hc = new global::System.HashCode(); var _sp = AsReadOnlySpan(); for (int _i = 0; _i < _sp.Length; _i++) _hc.Add(_sp[_i]); return _hc.ToHashCode(); }",
                f"        public static bool operator ==({bname} left, {bname} right) => left.Equals(right);",
                f"        public static bool operator !=({bname} left, {bname} right) => !left.Equals(right);",
                "    }",
                "",
            ]


def _emit_top_codec_methods(name: str, lines: list[str]) -> None:
    lines += [
        "    public readonly BistroError Encode(Span<byte> dest, out int bytesWritten)",
        "    {",
        "        var w = new BitWriter(dest);",
        "        var err = WriteTo(ref w);",
        "        if (err != BistroError.Ok) { bytesWritten = 0; return err; }",
        "        return w.Finish(out bytesWritten);",
        "    }",
        "",
        f"    public static BistroError Decode(ReadOnlySpan<byte> src, out {name} value, out int bytesRead)",
        "    {",
        "        var r = new BitReader(src);",
        "        var err = ReadFrom(ref r, out value);",
        "        if (err != BistroError.Ok) { bytesRead = 0; return err; }",
        "        return r.Finish(out bytesRead);",
        "    }",
    ]


def _emit_equatable_tail(name: str, hash_lines: list[str], lines: list[str]) -> None:
    lines.append(f"    public override readonly bool Equals(object? obj) => obj is {name} other && Equals(other);")
    lines.extend(hash_lines)
    lines += [
        f"    public static bool operator ==({name} left, {name} right) => left.Equals(right);",
        f"    public static bool operator !=({name} left, {name} right) => !left.Equals(right);",
    ]


def _emit_measure_member(f, masked_var: str | None, lines: list[str], ind: str, pos_var: str, uid: int) -> None:
    if f.kind == "reserved":
        lines.append(f"{ind}{pos_var} += {f.reserved_bits};")
    elif f.kind in ("bit", "byte"):
        lines.append(f"{ind}{pos_var} += {f.const_bits};")
    elif f.kind == "align":
        mask = f.align_bits - 1
        lines.append(f"{ind}{pos_var} += ({f.align_bits} - ({pos_var} & {mask})) & {mask};")
    else:
        assert f.type is not None
        _emit_measure_field(f.type, _pascal(f.name), masked_var, lines, ind, pos_var, uid)


def _emit_write_member(f, masked_var: str | None, cur_pkg: str, lines: list[str], ind: str, uid: int) -> None:
    if f.kind == "reserved":
        lines.append(f"{ind}if ((_err = w.WriteReserved({f.reserved_bits})) != BistroError.Ok) return _err;")
    elif f.kind in ("bit", "byte"):
        for w_bits, val64 in pack_const_bit_chunks(f, 64):
            lines.append(f"{ind}if ((_err = w.WriteBits(0x{val64:X}UL, {w_bits})) != BistroError.Ok) return _err;")
    elif f.kind == "align":
        lines.append(f"{ind}if ((_err = w.WriteAlign({f.align_bits})) != BistroError.Ok) return _err;")
    else:
        assert f.type is not None
        _emit_write_field(f.type, _pascal(f.name), masked_var, cur_pkg, lines, ind, uid)


def _emit_read_member(f, masked_var: str | None, cur_pkg: str, lines: list[str], ind: str) -> None:
    if f.kind == "reserved":
        lines.append(f"{ind}if ((_err = r.ReadReserved({f.reserved_bits})) != BistroError.Ok) return _err;")
    elif f.kind in ("bit", "byte"):
        for w_bits, val64 in pack_const_bit_chunks(f, 64):
            lines.append(f"{ind}if ((_err = r.ReadConstBits({w_bits}, 0x{val64:X}UL)) != BistroError.Ok) return _err;")
    elif f.kind == "align":
        lines.append(f"{ind}if ((_err = r.ReadAlign({f.align_bits})) != BistroError.Ok) return _err;")
    else:
        assert f.type is not None
        _emit_read_field(f.type, f.name, f"value.{_pascal(f.name)}", masked_var, cur_pkg, lines, ind)


def _emit_struct_or_message(
    d: StructDecl | MessageDecl,
    cur_pkg: str,
    decl_align: dict[str, int],
    strict_order: bool,
    lines: list[str],
) -> None:
    _check_cs_members(
        d,
        [(f.name, f.type.array_kind != "none") for f in d.named_fields if f.type is not None],
    )
    is_msg = isinstance(d, MessageDecl) and d.mask_bits > 0
    cs_name = _pascal(d.name)
    lines += [
        f"public struct {cs_name} : IBistroCodec<{cs_name}>, IEquatable<{cs_name}>",
        "{",
        f"    public const uint SchemaHash = 0x{d.schema_hash:08X}u;",
        f"    public const int MaxBits = {d.max_bits};",
        f"    public const int MaxBytes = {max_bytes(d.max_bits)};",
        "",
    ]
    nested_names = {_buf_name(f.name) for f in d.named_fields if f.type is not None and f.type.array_kind != "none"}
    _emit_inline_buffers(
        [(f.name, f.type) for f in d.named_fields if f.type is not None],
        cur_pkg,
        lines,
        nested_names,
    )
    if strict_order:
        for f in d.fields:
            cmt = format_field_comment(f)
            if f.kind != "field":
                lines.append(f"    // {cmt}")
            else:
                assert f.type is not None
                lines.append(
                    f"    public {_field_cs_type(f.type, f.name, cur_pkg, nested_names=nested_names)} {_pascal(f.name)}; // {cmt}"
                )
    else:
        for f in d.fields:
            if f.kind != "field":
                lines.append(f"    // {format_field_comment(f)}")
        emit_fields = sorted(
            d.named_fields,
            key=lambda f: -_field_cs_align(f.type, decl_align),  # type: ignore[arg-type]
        )
        for f in emit_fields:
            assert f.type is not None
            lines.append(
                f"    public {_field_cs_type(f.type, f.name, cur_pkg, nested_names=nested_names)} {_pascal(f.name)}; // {format_field_comment(f)}"
            )
    lines.append("")

    # IsZero
    if not d.can_be_zero:
        lines.append("    internal readonly bool IsZero() => false;")
    elif not d.named_fields:
        lines.append("    internal readonly bool IsZero() => true;")
    else:
        lines += ["    internal readonly bool IsZero()", "    {"]
        for idx, f in enumerate(d.named_fields):
            assert f.type is not None
            zv = f"_z{idx}"
            _emit_is_zero_var(f.type, _pascal(f.name), zv, lines, "        ")
            lines.append(f"        if (!{zv}) return false;")
        lines += ["        return true;", "    }"]
    lines.append("")

    # SelectMode & MeasureBits
    if not is_msg:
        lines += [
            "    internal readonly int MeasureBits(int _bitPos = 0)",
            "    {",
            "        int _start = _bitPos;",
        ]
        for idx, f in enumerate(d.fields):
            _emit_measure_member(f, None, lines, "        ", "_bitPos", idx * 16)
        lines += ["        return _bitPos - _start;", "    }", ""]
    else:
        assert isinstance(d, MessageDecl)
        mask_wire = 0 if d.mask_bits == 1 else d.mask_bits
        if d.has_align:
            lines += [
                "    private readonly int MeasureEndBit(int _bitPos, bool _masked, uint _mask)",
                "    {",
                f"        _bitPos += 1 + (_masked ? {mask_wire} : 0);",
            ]
            for idx, f in enumerate(d.fields):
                if not f.maskable:
                    _emit_measure_member(f, None, lines, "        ", "_bitPos", idx * 16)
                else:
                    assert f.mask_index is not None
                    lines.append(f"        if ((_mask & (1u << {f.mask_index})) != 0) {{")
                    _emit_measure_member(f, "_masked", lines, "            ", "_bitPos", idx * 16)
                    lines.append("        }")
            lines += ["        return _bitPos;", "    }", ""]

        lines += [
            "    private readonly void SelectMode(int _startBitPos, out bool useMasked, out uint mask)",
            "    {",
            "        mask = 0;",
        ]
        if d.has_align:
            for idx, f in enumerate(d.fields):
                if not f.maskable:
                    continue
                assert f.mask_index is not None and f.type is not None
                zv = f"_zf{idx}"
                _emit_is_zero_var(f.type, _pascal(f.name), zv, lines, "        ")
                lines.append(f"        if (!{zv}) mask |= 1u << {f.mask_index};")
            if d.mask_bits == 1:
                lines += [
                    "        if (mask != 0u) { useMasked = false; return; }",
                    "        useMasked = MeasureEndBit(_startBitPos, true, 0u) < MeasureEndBit(_startBitPos, false, uint.MaxValue);",
                ]
            else:
                lines += [
                    "        useMasked = MeasureEndBit(_startBitPos, true, mask) < MeasureEndBit(_startBitPos, false, uint.MaxValue);",
                ]
        else:
            if d.mask_bits > 1:
                lines.append("        int _saved = 0;")
            for idx, f in enumerate(d.fields):
                if not f.maskable:
                    continue
                assert f.mask_index is not None and f.type is not None
                pf = _pascal(f.name)
                zv = f"_zf{idx}"
                _emit_is_zero_var(f.type, pf, zv, lines, "        ")
                if d.mask_bits == 1:
                    lines.append(f"        if (!{zv}) mask = 1u;")
                else:
                    lines.append(f"        if ({zv}) {{")
                    lines.append(f"            _saved += {f.zero_bits};")
                    lines.append("        } else {")
                    lines.append(f"            mask |= 1u << {f.mask_index};")
                    if f.masked_nonzero_savings:
                        lines.append(f"            _saved += {f.masked_nonzero_savings};")
                    lines.append("        }")
            if d.mask_bits == 1:
                lines.append("        useMasked = mask == 0;")
            else:
                lines.append(f"        useMasked = _saved > {d.mask_bits};")
        lines += ["    }", ""]

        lines += [
            "    internal readonly int MeasureBits(int _bitPos = 0)",
            "    {",
            "        SelectMode(_bitPos, out bool _masked, out uint _mask);",
        ]
        if d.has_align:
            lines += [
                "        if (!_masked) _mask = uint.MaxValue;",
                "        return MeasureEndBit(_bitPos, _masked, _mask) - _bitPos;",
            ]
        else:
            lines += [
                f"        int _bits = 1 + (_masked ? {mask_wire} : 0);",
                "        if (!_masked) _mask = uint.MaxValue;",
            ]
            for idx, f in enumerate(d.fields):
                if not f.maskable:
                    _emit_measure_member(f, None, lines, "        ", "_bits", idx * 16)
                else:
                    assert f.mask_index is not None
                    lines.append(f"        if ((_mask & (1u << {f.mask_index})) != 0) {{")
                    _emit_measure_member(f, "_masked", lines, "            ", "_bits", idx * 16)
                    lines.append("        }")
            lines.append("        return _bits;")
        lines += ["    }", ""]

    # WriteTo (single pass)
    lines += ["    internal readonly BistroError WriteTo(ref BitWriter w)", "    {", "        BistroError _err = BistroError.Ok;"]
    if not is_msg:
        for idx, f in enumerate(d.fields):
            _emit_write_member(f, None, cur_pkg, lines, "        ", idx * 16)
    else:
        assert isinstance(d, MessageDecl)
        lines += [
            "        SelectMode(w.BitPosition, out bool _masked, out uint _mask);",
            "        if ((_err = w.WriteBool(_masked)) != BistroError.Ok) return _err;",
        ]
        if d.mask_bits > 1:
            lines.append(f"        if (_masked && (_err = w.WriteUBits(_mask, {d.mask_bits})) != BistroError.Ok) return _err;")
        lines.append("        if (!_masked) _mask = uint.MaxValue;")
        for idx, f in enumerate(d.fields):
            if not f.maskable:
                _emit_write_member(f, None, cur_pkg, lines, "        ", idx * 16)
            else:
                assert f.mask_index is not None
                lines.append(f"        if ((_mask & (1u << {f.mask_index})) != 0) {{")
                _emit_write_member(f, "_masked", cur_pkg, lines, "            ", idx * 16)
                lines.append("        }")
    lines += ["        return _err;", "    }", ""]

    # ReadFrom (single pass)
    lines += [
        f"    internal static BistroError ReadFrom(ref BitReader r, out {cs_name} value)",
        "    {",
        "        value = default;",
        "        BistroError _err = BistroError.Ok;",
    ]
    if not is_msg:
        for f in d.fields:
            _emit_read_member(f, None, cur_pkg, lines, "        ")
    else:
        assert isinstance(d, MessageDecl)
        lines += [
            "        if ((_err = r.ReadBool(out bool _masked)) != BistroError.Ok) return _err;",
            "        uint _mask = uint.MaxValue;",
        ]
        if d.mask_bits == 1:
            lines.append("        if (_masked) _mask = 0;")
        else:
            lines.append(
                f"        if (_masked) {{ if ((_err = r.ReadUBits({d.mask_bits}, out ulong _rm)) != BistroError.Ok) return _err; _mask = (uint)_rm; }}"
            )
        for f in d.fields:
            if not f.maskable:
                _emit_read_member(f, None, cur_pkg, lines, "        ")
            else:
                assert f.mask_index is not None
                lines.append(f"        if ((_mask & (1u << {f.mask_index})) != 0) {{")
                _emit_read_member(f, "_masked", cur_pkg, lines, "            ")
                lines.append("        }")
    lines += ["        return _err;", "    }", ""]

    _emit_top_codec_methods(cs_name, lines)
    lines.append("")

    # IEquatable<T>
    if not d.named_fields:
        lines.append(f"    public readonly bool Equals({cs_name} other) => true;")
        hash_lines = ["    public override readonly int GetHashCode() => 0;"]
    else:
        eq_expr = " && ".join(
            _field_eq_cs(f.type, _pascal(f.name), f"other.{_pascal(f.name)}")
            for f in d.named_fields
            if f.type is not None
        )
        lines.append(f"    public readonly bool Equals({cs_name} other) => {eq_expr};")
        adds = " ".join(f"_hc.Add({_pascal(f.name)});" for f in d.named_fields)
        hash_lines = [
            f"    public override readonly int GetHashCode() {{ var _hc = new global::System.HashCode(); {adds} return _hc.ToHashCode(); }}"
        ]
    _emit_equatable_tail(cs_name, hash_lines, lines)
    lines += ["}", ""]


def _emit_union(d: UnionDecl, cur_pkg: str, lines: list[str]) -> None:
    _check_cs_members(
        d,
        [(v.name, v.type is not None and v.type.array_kind != "none") for v in d.variants],
    )
    tag_t = _uint_cs(max(d.tag_bits, 1))
    cs_name = _pascal(d.name)
    payload_variants = [v for v in d.variants if v.type is not None]
    has_payload = bool(payload_variants)

    lines += [
        f"public struct {cs_name} : IBistroCodec<{cs_name}>, IEquatable<{cs_name}>",
        "{",
        f"    public const uint SchemaHash = 0x{d.schema_hash:08X}u;",
        f"    public const int MaxBits = {d.max_bits};",
        f"    public const int MaxBytes = {max_bytes(d.max_bits)};",
        "",
        f"    public enum Tag : {tag_t}",
        "    {",
    ]
    for idx, v in enumerate(d.variants):
        lines.append(f"        {_pascal(v.name)} = {idx},")
    lines += ["    }", ""]

    nested_names = {"Tag", "Variants"} | {
        _buf_name(v.name) for v in payload_variants if v.type is not None and v.type.array_kind != "none"
    }
    _emit_inline_buffers(
        [(v.name, v.type) for v in payload_variants if v.type is not None], cur_pkg, lines, nested_names
    )

    if has_payload:
        lines += [
            "    [StructLayout(LayoutKind.Explicit)]",
            "    private struct Variants",
            "    {",
        ]
        for v in payload_variants:
            assert v.type is not None
            lines.append(
                f"        [FieldOffset(0)] public {_field_cs_type(v.type, v.name, cur_pkg, nested_names=nested_names)} {_pascal(v.name)};"
            )
        lines += [
            "    }",
            "",
            "    private Variants _v;",
            "    private Tag _kind;",
            "    public Tag Kind",
            "    {",
            "        readonly get => _kind;",
            "        set { if (_kind != value) { _v = default; _kind = value; } }",
            "    }",
        ]
    else:
        lines.append("    public Tag Kind;")
    if has_payload:
        lines.append("")
        for v in payload_variants:
            assert v.type is not None
            pv = _pascal(v.name)
            lines.append(
                f"    [UnscopedRef] public ref {_field_cs_type(v.type, v.name, cur_pkg, nested_names=nested_names)} {pv} => ref _v.{pv};"
            )
    lines.append("")

    # Factory methods
    kind_field = "_kind" if has_payload else "Kind"
    for v in d.variants:
        pv = _pascal(v.name)
        if v.type is None:
            lines.append(f"    public static {cs_name} From{pv}() => new() {{ {kind_field} = Tag.{pv} }};")
        else:
            ft = _field_cs_type(v.type, v.name, cur_pkg, nested_names=nested_names)
            lines.append(
                f"    public static {cs_name} From{pv}({ft} value) "
                f"{{ {cs_name} _u = default; _u._kind = Tag.{pv}; _u._v.{pv} = value; return _u; }}"
            )
    lines.append("")

    # MeasureBits
    lines += [
        "    internal readonly int MeasureBits(int _bitPos = 0)",
        "    {",
        "        int _start = _bitPos;",
        f"        _bitPos += {d.tag_bits};",
        "        switch (Kind) {",
    ]
    for idx, v in enumerate(d.variants):
        pv = _pascal(v.name)
        lines.append(f"            case Tag.{pv}:")
        if v.type is not None:
            _emit_measure_field(v.type, f"_v.{pv}", None, lines, "                ", "_bitPos", idx * 16)
        lines.append("                break;")
    lines += ["        }", "        return _bitPos - _start;", "    }", ""]

    # WriteTo
    lines += ["    internal readonly BistroError WriteTo(ref BitWriter w)", "    {", "        BistroError _err = BistroError.Ok;"]
    if d.tag_bits > 0:
        lines.append(f"        if ((uint)Kind >= {len(d.variants)}u) return BistroError.OutOfRange;")
        lines.append(f"        if ((_err = w.WriteUBits((ulong)Kind, {d.tag_bits})) != BistroError.Ok) return _err;")
    lines.append("        switch (Kind) {")
    for idx, v in enumerate(d.variants):
        pv = _pascal(v.name)
        lines.append(f"            case Tag.{pv}:")
        if v.type is not None:
            _emit_write_field(v.type, f"_v.{pv}", None, cur_pkg, lines, "                ", idx * 16)
        lines.append("                break;")
    lines += ["            default: return BistroError.OutOfRange;", "        }", "        return _err;", "    }", ""]

    # ReadFrom
    lines += [
        f"    internal static BistroError ReadFrom(ref BitReader r, out {cs_name} value)",
        "    {",
        "        value = default;",
        "        BistroError _err = BistroError.Ok;",
    ]
    if d.tag_bits > 0:
        lines.append(f"        if ((_err = r.ReadUBits({d.tag_bits}, out ulong _tag)) != BistroError.Ok) return _err;")
        lines.append(f"        if (_tag >= {len(d.variants)}UL) return BistroError.InvalidTag;")
        lines.append(f"        value.{kind_field} = (Tag)_tag;")
    else:
        lines.append(f"        value.{kind_field} = (Tag)0;")
    lines.append("        switch (value.Kind) {")
    for v in d.variants:
        pv = _pascal(v.name)
        lines.append(f"            case Tag.{pv}:")
        if v.type is not None:
            _emit_read_field(v.type, v.name, f"value._v.{pv}", None, cur_pkg, lines, "                ")
        lines.append("                break;")
    lines += ["        }", "        return _err;", "    }", ""]

    _emit_top_codec_methods(cs_name, lines)
    lines.append("")

    # IEquatable<T> (compares only active variant)
    lines += [
        f"    public readonly bool Equals({cs_name} other)",
        "    {",
        "        if (Kind != other.Kind) return false;",
        "        return Kind switch",
        "        {",
    ]
    for v in d.variants:
        pv = _pascal(v.name)
        if v.type is None:
            lines.append(f"            Tag.{pv} => true,")
        else:
            lines.append(f"            Tag.{pv} => {_field_eq_cs(v.type, f'_v.{pv}', f'other._v.{pv}')},")
    lines += [
        "            _ => false,",
        "        };",
        "    }",
    ]
    if not has_payload:
        uhash = ["    public override readonly int GetHashCode() => Kind.GetHashCode();"]
    else:
        uhash = [
            "    public override readonly int GetHashCode()",
            "    {",
            "        var _hc = new global::System.HashCode();",
            "        _hc.Add(Kind);",
            "        switch (Kind) {",
        ]
        for v in payload_variants:
            pv = _pascal(v.name)
            uhash.append(f"            case Tag.{pv}: _hc.Add(_v.{pv}); break;")
        uhash += [
            "        }",
            "        return _hc.ToHashCode();",
            "    }",
        ]
    _emit_equatable_tail(cs_name, uhash, lines)
    lines += ["}", ""]


def _validate_cs_unit(unit: CompiledUnit) -> None:
    pkg_types: dict[str, set[str]] = {}
    pkg_consts: dict[str, set[str]] = {}
    for sf in unit.files.values():
        _ns_cs(sf.package, sf.package_loc)
        tset = pkg_types.setdefault(sf.package, {"BistroSchema"})
        cset = pkg_consts.setdefault(sf.package, {"SchemaHash"})
        stem_cls = f"{_pascal_checked(sf.path.stem, 'schema filename', sf.package_loc)}BistroSchema"
        tset.add(stem_cls)
        for c in sf.consts:
            cname = _pascal_checked(c.name, f"const {c.fqn}", c.loc)
            if cname in cset:
                raise BistroError(f"C# PascalCase const collision on {cname!r} in {c.fqn}", c.loc)
            cset.add(cname)
        for d in sf.decls:
            cs_name = _pascal_checked(d.name, f"type {d.fqn}", d.loc)
            if cs_name in tset:
                raise BistroError(f"C# PascalCase type collision on {cs_name!r} in {d.fqn}", d.loc)
            tset.add(cs_name)
            if isinstance(d, (EnumDecl, FlagsDecl)):
                ext_name = f"{cs_name}Ext"
                if ext_name in tset:
                    raise BistroError(f"C# helper class collision on {ext_name!r} in {d.fqn}", d.loc)
                tset.add(ext_name)
                seen_items: set[str] = set()
                for it in d.items:
                    iname = _pascal_checked(it.name, f"item in {d.fqn}", it.loc)
                    if iname in seen_items:
                        raise BistroError(f"C# PascalCase item collision on {iname!r} in {d.fqn}", it.loc)
                    seen_items.add(iname)


def _emit_file(unit: CompiledUnit, sf: SchemaFile, decl_align: dict[str, int], strict_order: bool) -> str:
    file_decl_fqns = {d.fqn for d in sf.decls}
    ordered_decls = [d for d in unit.topo_order if d.fqn in file_decl_fqns]

    lines: list[str] = [
        "// Generated by bistroc (BISTRO v1). Do not edit.",
        "#nullable enable",
        "",
        "using System;",
        "using System.Diagnostics.CodeAnalysis;",
        "using System.Runtime.CompilerServices;",
        "using System.Runtime.InteropServices;",
        "using Bistro;",
        "",
        f"namespace {_ns_cs(sf.package, sf.package_loc)};",
        "",
    ]
    if sf.path == unit.root.path:
        stem_cls = f"{_pascal(sf.path.stem)}BistroSchema"
        lines += [
            f"public static class {stem_cls}",
            "{",
            f"    public const uint SchemaHash = 0x{unit.schema_hash:08X}u;",
            "}",
            "",
        ]
    if sf.path == unit.root.path or sf.consts:
        lines += [
            "public static partial class BistroSchema",
            "{",
        ]
        if sf.path == unit.root.path:
            lines += [
                "#if !BISTRO_OMIT_UNIT_SCHEMA_HASH",
                f"    public const uint SchemaHash = 0x{unit.schema_hash:08X}u;",
                "#endif",
            ]
        for c in sf.consts:
            lines.append(_emit_const_cs(c))
        lines += [
            "}",
            "",
        ]

    for d in ordered_decls:
        if isinstance(d, EnumDecl):
            ut = _enum_cs_type(d)
            cs_name = _pascal(d.name)
            lines.append(f"public enum {cs_name} : {ut}")
            lines.append("{")
            for it in d.items:
                lines.append(f"    {_pascal(it.name)} = {_cs_int_lit(it.value, d.is_signed)},")
            lines += ["}", ""]
            cond = " or ".join(
                f"{cs_name}.{_pascal(it.name)}" for it in sorted(d.items, key=lambda x: x.value)
            )
            lines += [
                f"public static class {cs_name}Ext",
                "{",
                f"    public const uint SchemaHash = 0x{d.schema_hash:08X}u;",
                f"    public static bool IsValid({cs_name} v) => v is {cond};",
                "}",
                "",
            ]
        elif isinstance(d, FlagsDecl):
            ut = _uint_cs(d.width)
            cs_name = _pascal(d.name)
            lines.append(f"// flags {d.name}: {d.width}b, valid_mask = 0x{d.valid_mask:X}")
            lines.append("[Flags]")
            lines.append(f"public enum {cs_name} : {ut}")
            lines.append("{")
            for it in d.items:
                lines.append(f"    {_pascal(it.name)} = ({ut})(1UL << {it.bit}), // bit {it.bit}")
            lines += ["}", ""]
            lines += [
                f"public static class {cs_name}Ext",
                "{",
                f"    public const uint SchemaHash = 0x{d.schema_hash:08X}u;",
                f"    public const ulong ValidMask = 0x{d.valid_mask:X}UL;",
                f"    public static bool IsValid({cs_name} v) => ((ulong)v & ~ValidMask) == 0UL;",
                "}",
                "",
            ]
        elif isinstance(d, (StructDecl, MessageDecl)):
            _emit_struct_or_message(d, sf.package, decl_align, strict_order, lines)
        elif isinstance(d, UnionDecl):
            _emit_union(d, sf.package, lines)

    return "\n".join(lines)


def generate(unit: CompiledUnit, out_dir: Path, *, strict_order: bool = True) -> list[Path]:
    _validate_cs_unit(unit)
    decl_align = _compute_decl_alignments(unit)
    written: list[Path] = []
    seen_out: dict[str, Path] = {}
    for sf in unit.files.values():
        rel = sf.rel_path or Path(sf.path.name)
        out_path = out_dir / rel.with_name(f"{_pascal(rel.stem)}.Bistro.g.cs")
        out_key = out_path.as_posix().lower()
        if out_key in seen_out and seen_out[out_key] != sf.path:
            raise BistroError(
                f"C# output filename collision on {out_path.name!r} ({sf.path.name} vs {seen_out[out_key].name})",
                sf.package_loc,
            )
        seen_out[out_key] = sf.path
        write_if_changed(out_path, _emit_file(unit, sf, decl_align, strict_order))
        written.append(out_path)
    return written
