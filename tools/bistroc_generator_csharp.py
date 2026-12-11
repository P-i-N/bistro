"""bistroc_generator_csharp - C# (.NET 8+, zero-alloc Span<byte>) generator."""

from __future__ import annotations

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

_CS_RESERVED_MEMBERS = {
    "MaxBits",
    "MaxBytes",
    "SchemaHash",
    "IsZero",
    "MeasureBits",
    "SelectMode",
    "WriteTo",
    "ReadFrom",
    "Encode",
    "Decode",
    "Equals",
    "GetHashCode",
    "ToString",
    "GetType",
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


def _ns_cs(pkg: str, loc=None) -> str:
    parts = []
    for p in pkg.split("."):
        pp = _pascal(p)
        if pp in _CS_KEYWORDS:
            raise BistroError(f"C# reserved keyword {pp!r} in package {pkg!r}", loc)
        parts.append(pp)
    return ".".join(parts)


def _fqn_cs(d: Decl, cur_pkg: str) -> str:
    cs_name = _pascal(d.name)
    return cs_name if d.package == cur_pkg else f"global::{_ns_cs(d.package)}.{cs_name}"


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
    return str(val)


def _emit_const_cs(c: ConstDecl) -> str:
    pname = _pascal(c.name)
    v = c.value
    if -2147483648 <= v <= 2147483647:
        return f"    public const int {pname} = {v};"
    if 0 <= v <= 0xFFFFFFFF:
        return f"    public const uint {pname} = {v}u;"
    if v < 0:
        return f"    public const long {pname} = {v}L;"
    return f"    public const ulong {pname} = {v}UL;"


def _base_cs_type(t: TypeRef, cur_pkg: str) -> str:
    if t.resolved is not None:
        return _fqn_cs(t.resolved, cur_pkg)
    b = t.base
    if b == "bool":
        return "bool"
    if b == "bytes":
        return "byte"
    if b == "float16":
        return "Half"
    if b == "float":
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
    fp = parse_fixed_prim(b)
    if fp:
        kind, w = fp
        if kind == "ubits":
            return _uint_cs(w)
        if kind == "sbits":
            return _sint_cs(w)
        if kind in ("unorm", "snorm"):
            return "float"
    raise AssertionError(f"Unhandled C# base type: {b}")


def _base_cs_align(t: TypeRef, decl_align: dict[str, int]) -> int:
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
    raise AssertionError(f"Unhandled C# base alignment: {b}")


def _field_cs_align(t: TypeRef, decl_align: dict[str, int]) -> int:
    if t.base == "bytes":
        return 1 if t.array_kind == "fixed" else 4
    elem_a = _base_cs_align(t, decl_align)
    if t.array_kind == "bounded":
        return max(elem_a, 4)  # BistroRepeated contains int _count
    return elem_a


def _compute_decl_alignments(unit: CompiledUnit) -> dict[str, int]:
    decl_align: dict[str, int] = {}
    for d in unit.topo_order:
        if isinstance(d, EnumDecl):
            decl_align[d.fqn] = _uint_bytes(d.width)
        elif isinstance(d, (StructDecl, MessageDecl)):
            decl_align[d.fqn] = max((_field_cs_align(f.type, decl_align) for f in d.fields), default=1)
        elif isinstance(d, UnionDecl):
            decl_align[d.fqn] = max(
                (_field_cs_align(v.type, decl_align) for v in d.variants if v.type is not None),
                default=1,
            )
    return decl_align


def _buf_name(field_name: str) -> str:
    return f"{_pascal(field_name)}Buf"


def _field_cs_type(t: TypeRef, field_name: str, cur_pkg: str) -> str:
    if t.base == "bytes":
        inner = _buf_name(field_name) if t.array_kind == "fixed" else f"BistroBytes<{_buf_name(field_name)}>"
    elif t.array_kind == "fixed":
        inner = _buf_name(field_name)
    elif t.array_kind == "bounded":
        inner = f"BistroRepeated<{_base_cs_type(t, cur_pkg)}, {_buf_name(field_name)}>"
    else:
        inner = _base_cs_type(t, cur_pkg)
    return f"{inner}?" if t.optional else inner


def _is_zero_base(t: TypeRef, expr: str) -> str:
    if t.resolved is not None:
        if isinstance(t.resolved, EnumDecl):
            return f"({expr} == 0)"
        if isinstance(t.resolved, UnionDecl):
            return "false"
        return f"{expr}.IsZero()"
    b = t.base
    if b == "bool":
        return f"!{expr}"
    if b == "float16":
        return f"({expr} == Half.Zero)"
    fp = parse_fixed_prim(b)
    if fp:
        kind, w = fp
        if kind == "unorm":
            return f"BitCodec.IsZeroUNorm({expr}, {w})"
        if kind == "snorm":
            return f"BitCodec.IsZeroSNorm({expr}, {w})"
    return f"({expr} == 0)"


def _emit_is_zero_var(t: TypeRef, expr: str, var_name: str, lines: list[str], ind: str) -> None:
    if t.optional:
        lines.append(f"{ind}bool {var_name} = !{expr}.HasValue;")
        return
    if t.array_kind == "bounded":
        lines.append(f"{ind}bool {var_name} = {expr}.Count == 0;")
        return
    if t.array_kind == "fixed":
        assert t.array_size is not None
        lines += [
            f"{ind}bool {var_name} = true;",
            f"{ind}for (int _i = 0; _i < {t.array_size}; _i++) {{",
            f"{ind}    if (!{_is_zero_base(t, f'{expr}[_i]')}) {{ {var_name} = false; break; }}",
            f"{ind}}}",
        ]
        return
    lines.append(f"{ind}bool {var_name} = {_is_zero_base(t, expr)};")


def _measure_base(t: TypeRef, expr: str) -> str:
    if t.resolved is not None:
        if isinstance(t.resolved, EnumDecl):
            if t.resolved.is_varint:
                nb = VARINT_BYTES[t.resolved.base_type]
                if t.resolved.is_signed:
                    return f"BitCodec.MeasureVarSInt((long){expr}, {nb})"
                return f"BitCodec.MeasureVarUInt((ulong){expr}, {nb})"
            return str(t.resolved.width)
        return f"{expr}.MeasureBits()"
    b = t.base
    if b == "bool":
        return "1"
    if b == "float16":
        return "16"
    if b == "float":
        return "32"
    if b == "double":
        return "64"
    if b in VARINT_BYTES:
        nb = VARINT_BYTES[b]
        if b.startswith("u"):
            return f"BitCodec.MeasureVarUInt({expr}, {nb})"
        return f"BitCodec.MeasureVarSInt({expr}, {nb})"
    fp = parse_fixed_prim(b)
    if fp:
        return str(fp[1])
    raise AssertionError(f"Unhandled C# measure base: {b}")


def _bounded_len_exprs(t: TypeRef, masked_var: str | None) -> tuple[str, str]:
    l0 = t.length_bits(False)
    l1 = t.length_bits(True)
    if masked_var is None:
        return str(l0), "0"
    lb_expr = str(l0) if l0 == l1 else f"({masked_var} ? {l1} : {l0})"
    off_expr = f"({masked_var} ? 1 : 0)"
    return lb_expr, off_expr


def _emit_measure_field(
    t: TypeRef, expr: str, masked_var: str | None, lines: list[str], ind: str, acc: str
) -> None:
    if t.optional:
        lines.append(f"{ind}{acc} += 1;")
        lines.append(f"{ind}if ({expr}.HasValue) {{")
        lines.append(f"{ind}    var _v = {expr}.GetValueOrDefault();")
        inner = TypeRef(
            base=t.base, array_kind=t.array_kind, array_size=t.array_size, optional=False, resolved=t.resolved
        )
        _emit_measure_field(inner, "_v", None, lines, ind + "    ", acc)
        lines.append(f"{ind}}}")
        return

    if t.base == "bytes":
        assert t.array_size is not None
        if t.array_kind == "fixed":
            lines.append(f"{ind}{acc} += {t.array_size * 8};")
        else:
            lb_expr, _ = _bounded_len_exprs(t, masked_var)
            lines.append(f"{ind}{acc} += {lb_expr} + {expr}.Count * 8;")
        return

    if t.array_kind == "bounded":
        assert t.array_size is not None
        lb_expr, _ = _bounded_len_exprs(t, masked_var)
        lines.append(f"{ind}{acc} += {lb_expr};")
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    var _sp = {expr}.AsReadOnlySpan();")
        lines.append(f"{ind}    for (int _i = 0; _i < _sp.Length; _i++) {acc} += {_measure_base(t, '_sp[_i]')};")
        lines.append(f"{ind}}}")
        return

    if t.array_kind == "fixed":
        assert t.array_size is not None
        lines.append(f"{ind}for (int _i = 0; _i < {t.array_size}; _i++) {acc} += {_measure_base(t, f'{expr}[_i]')};")
        return

    lines.append(f"{ind}{acc} += {_measure_base(t, expr)};")


def _emit_write_base(t: TypeRef, expr: str, cur_pkg: str, lines: list[str], ind: str) -> None:
    if t.resolved is not None:
        if isinstance(t.resolved, EnumDecl):
            fn = f"{_fqn_cs(t.resolved, cur_pkg)}Ext.IsValid"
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
            lines.append(f"{ind}if ((_err = w.WriteUBits({expr}, {w})) != BistroError.Ok) return _err;")
        elif kind == "sbits":
            lines.append(f"{ind}if ((_err = w.WriteSBits({expr}, {w})) != BistroError.Ok) return _err;")
        elif kind == "unorm":
            lines.append(f"{ind}if ((_err = w.WriteUNorm({expr}, {w})) != BistroError.Ok) return _err;")
        elif kind == "snorm":
            lines.append(f"{ind}if ((_err = w.WriteSNorm({expr}, {w})) != BistroError.Ok) return _err;")


def _emit_write_field(
    t: TypeRef, expr: str, masked_var: str | None, cur_pkg: str, lines: list[str], ind: str
) -> None:
    if t.optional:
        lines.append(f"{ind}if ((_err = w.WriteBool({expr}.HasValue)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}if ({expr}.HasValue) {{")
        lines.append(f"{ind}    var _v = {expr}.GetValueOrDefault();")
        inner = TypeRef(
            base=t.base, array_kind=t.array_kind, array_size=t.array_size, optional=False, resolved=t.resolved
        )
        _emit_write_field(inner, "_v", None, cur_pkg, lines, ind + "    ")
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
            lines.append(
                f"{ind}if ((_err = w.WriteBytes({expr}.AsReadOnlySpan(), {t.array_size}, {lb_expr}, {off_expr})) != BistroError.Ok) return _err;"
            )
        return

    if t.array_kind == "bounded":
        assert t.array_size is not None
        lb_expr, off_expr = _bounded_len_exprs(t, masked_var)
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    var _sp = {expr}.AsReadOnlySpan();")
        lines.append(f"{ind}    int _off = {off_expr};")
        lines.append(f"{ind}    int _lb = {lb_expr};")
        lines.append(f"{ind}    if (_sp.Length < _off || _sp.Length > {t.array_size}) return BistroError.OutOfRange;")
        lines.append(f"{ind}    if (_lb > 0 && (_err = w.WriteUBits((ulong)(_sp.Length - _off), _lb)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}    for (int _i = 0; _i < _sp.Length; _i++) {{")
        _emit_write_base(t, "_sp[_i]", cur_pkg, lines, ind + "        ")
        lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return

    if t.array_kind == "fixed":
        assert t.array_size is not None
        lines.append(f"{ind}for (int _i = 0; _i < {t.array_size}; _i++) {{")
        _emit_write_base(t, f"{expr}[_i]", cur_pkg, lines, ind + "    ")
        lines.append(f"{ind}}}")
        return

    _emit_write_base(t, expr, cur_pkg, lines, ind)


def _emit_read_base(t: TypeRef, target: str, cur_pkg: str, lines: list[str], ind: str) -> None:
    if t.resolved is not None:
        fqn = _fqn_cs(t.resolved, cur_pkg)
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
        elif kind == "sbits":
            lines.append(f"{ind}{{")
            lines.append(f"{ind}    if ((_err = r.ReadSBits({w}, out long _s)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    {target} = ({ct})_s;")
            lines.append(f"{ind}}}")
        elif kind == "unorm":
            lines.append(f"{ind}if ((_err = r.ReadUNorm({w}, out {target})) != BistroError.Ok) return _err;")
        elif kind == "snorm":
            lines.append(f"{ind}if ((_err = r.ReadSNorm({w}, out {target})) != BistroError.Ok) return _err;")


def _emit_read_field(
    t: TypeRef, field_name: str, target: str, masked_var: str | None, cur_pkg: str, lines: list[str], ind: str
) -> None:
    if t.optional:
        inner = TypeRef(
            base=t.base, array_kind=t.array_kind, array_size=t.array_size, optional=False, resolved=t.resolved
        )
        inner_t = _field_cs_type(inner, field_name, cur_pkg)
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    if ((_err = r.ReadBool(out bool _has)) != BistroError.Ok) return _err;")
        lines.append(f"{ind}    if (_has) {{")
        lines.append(f"{ind}        {inner_t} _tmp = default;")
        _emit_read_field(inner, field_name, "_tmp", None, cur_pkg, lines, ind + "        ")
        lines.append(f"{ind}        {target} = _tmp;")
        lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return

    if t.base == "bytes":
        assert t.array_size is not None
        if t.array_kind == "fixed":
            lines.append(
                f"{ind}if ((_err = r.ReadBytes({target}.AsSpan(), {t.array_size}, 0, {t.array_size}, out _)) != BistroError.Ok) return _err;"
            )
        else:
            lb_expr, off_expr = _bounded_len_exprs(t, masked_var)
            lines += [
                f"{ind}{{",
                f"{ind}    if ((_err = r.ReadBytes({target}.AsWritableSpan(), {t.array_size}, {lb_expr}, {off_expr}, out int _bcnt)) != BistroError.Ok) return _err;",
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
        _emit_read_base(t, "_wsp[_i]", cur_pkg, lines, ind + "        ")
        lines.append(f"{ind}    }}")
        lines.append(f"{ind}}}")
        return

    if t.array_kind == "fixed":
        assert t.array_size is not None
        lines.append(f"{ind}for (int _i = 0; _i < {t.array_size}; _i++) {{")
        _emit_read_base(t, f"{target}[_i]", cur_pkg, lines, ind + "    ")
        lines.append(f"{ind}}}")
        return

    _emit_read_base(t, target, cur_pkg, lines, ind)


def _check_cs_members(d: Decl, raw_names: list[tuple[str, bool]]) -> None:
    seen: set[str] = set(_CS_RESERVED_MEMBERS)
    seen.add(_pascal(d.name))
    if isinstance(d, UnionDecl):
        seen.update({"Tag", "Kind", "Variants"})
    for rname, is_array in raw_names:
        pname = _pascal(rname)
        if pname in seen or pname in _CS_KEYWORDS:
            raise BistroError(f"C# PascalCase member collision on {pname!r} in {d.fqn}", d.loc)
        seen.add(pname)
        if is_array:
            bname = _buf_name(rname)
            if bname in seen:
                raise BistroError(f"C# buffer struct collision on {bname!r} in {d.fqn}", d.loc)
            seen.add(bname)


def _emit_inline_buffers(fields: list[tuple[str, TypeRef]], cur_pkg: str, lines: list[str]) -> None:
    for fname, t in fields:
        if t.array_kind != "none":
            assert t.array_size is not None
            bname = _buf_name(fname)
            elem_t = _base_cs_type(t, cur_pkg)
            lines += [
                f"    [InlineArray({t.array_size})]",
                f"    public struct {bname} : IEquatable<{bname}>",
                "    {",
                f"        private {elem_t} _e0;",
                f"        [UnscopedRef] public Span<{elem_t}> AsSpan() => MemoryMarshal.CreateSpan(ref _e0, {t.array_size});",
                f"        [UnscopedRef] public readonly ReadOnlySpan<{elem_t}> AsReadOnlySpan() => MemoryMarshal.CreateReadOnlySpan(ref Unsafe.AsRef(in _e0), {t.array_size});",
                f"        public readonly bool Equals({bname} other) => AsReadOnlySpan().SequenceEqual(other.AsReadOnlySpan());",
                f"        public override readonly bool Equals(object? obj) => obj is {bname} other && Equals(other);",
                "        public override readonly int GetHashCode() => 0;",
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


def _emit_equatable_tail(name: str, lines: list[str]) -> None:
    lines += [
        f"    public override readonly bool Equals(object? obj) => obj is {name} other && Equals(other);",
        "    public override readonly int GetHashCode() => 0;",
        f"    public static bool operator ==({name} left, {name} right) => left.Equals(right);",
        f"    public static bool operator !=({name} left, {name} right) => !left.Equals(right);",
    ]


def _emit_struct_or_message(
    d: StructDecl | MessageDecl,
    cur_pkg: str,
    decl_align: dict[str, int],
    strict_order: bool,
    lines: list[str],
) -> None:
    _check_cs_members(d, [(f.name, f.type.array_kind != "none") for f in d.fields])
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
    _emit_inline_buffers([(f.name, f.type) for f in d.fields], cur_pkg, lines)
    emit_fields = (
        d.fields
        if strict_order
        else sorted(d.fields, key=lambda f: -_field_cs_align(f.type, decl_align))
    )
    for f in emit_fields:
        lines.append(f"    public {_field_cs_type(f.type, f.name, cur_pkg)} {_pascal(f.name)};")
    lines.append("")

    # IsZero
    if not d.can_be_zero:
        lines.append("    internal readonly bool IsZero() => false;")
    elif not d.fields:
        lines.append("    internal readonly bool IsZero() => true;")
    else:
        lines += ["    internal readonly bool IsZero()", "    {"]
        for idx, f in enumerate(d.fields):
            zv = f"_z{idx}"
            _emit_is_zero_var(f.type, _pascal(f.name), zv, lines, "        ")
            lines.append(f"        if (!{zv}) return false;")
        lines += ["        return true;", "    }"]
    lines.append("")

    # SelectMode & MeasureBits
    if not is_msg:
        lines += ["    internal readonly int MeasureBits()", "    {", "        int _bits = 0;"]
        for f in d.fields:
            _emit_measure_field(f.type, _pascal(f.name), None, lines, "        ", "_bits")
        lines += ["        return _bits;", "    }", ""]
    else:
        assert isinstance(d, MessageDecl)
        mask_wire = 0 if d.mask_bits == 1 else d.mask_bits
        lines += [
            "    private readonly void SelectMode(out bool useMasked, out ulong mask)",
            "    {",
            "        mask = 0;",
        ]
        if d.mask_bits > 1:
            lines.append("        int _saved = 0;")
        for idx, f in enumerate(d.fields):
            if not f.maskable:
                continue
            assert f.mask_index is not None
            pf = _pascal(f.name)
            zv = f"_zf{idx}"
            _emit_is_zero_var(f.type, pf, zv, lines, "        ")
            if d.mask_bits == 1:
                lines.append(f"        if (!{zv}) mask = 1UL;")
            else:
                lines.append(f"        if ({zv}) {{")
                lines.append(f"            _saved += {f.zero_bits};")
                lines.append("        } else {")
                lines.append(f"            mask |= 1UL << {f.mask_index};")
                if f.masked_nonzero_savings:
                    lines.append(f"            _saved += {f.masked_nonzero_savings};")
                lines.append("        }")
        if d.mask_bits == 1:
            lines.append("        useMasked = mask == 0;")
        else:
            lines.append(f"        useMasked = _saved > {d.mask_bits};")
        lines += [
            "    }",
            "",
            "    internal readonly int MeasureBits()",
            "    {",
            "        SelectMode(out bool _masked, out ulong _mask);",
            f"        int _bits = 1 + (_masked ? {mask_wire} : 0);",
            "        if (!_masked) _mask = ulong.MaxValue;",
        ]
        for f in d.fields:
            pf = _pascal(f.name)
            if not f.maskable:
                _emit_measure_field(f.type, pf, None, lines, "        ", "_bits")
            else:
                assert f.mask_index is not None
                lines.append(f"        if ((_mask & (1UL << {f.mask_index})) != 0) {{")
                _emit_measure_field(f.type, pf, "_masked", lines, "            ", "_bits")
                lines.append("        }")
        lines += ["        return _bits;", "    }", ""]

    # WriteTo (single pass)
    lines += ["    internal readonly BistroError WriteTo(ref BitWriter w)", "    {", "        BistroError _err = BistroError.Ok;"]
    if not is_msg:
        for f in d.fields:
            _emit_write_field(f.type, _pascal(f.name), None, cur_pkg, lines, "        ")
    else:
        assert isinstance(d, MessageDecl)
        lines += [
            "        SelectMode(out bool _masked, out ulong _mask);",
            "        if ((_err = w.WriteBool(_masked)) != BistroError.Ok) return _err;",
        ]
        if d.mask_bits > 1:
            lines.append(f"        if (_masked && (_err = w.WriteUBits(_mask, {d.mask_bits})) != BistroError.Ok) return _err;")
        lines.append("        if (!_masked) _mask = ulong.MaxValue;")
        for f in d.fields:
            pf = _pascal(f.name)
            if not f.maskable:
                _emit_write_field(f.type, pf, None, cur_pkg, lines, "        ")
            else:
                assert f.mask_index is not None
                lines.append(f"        if ((_mask & (1UL << {f.mask_index})) != 0) {{")
                _emit_write_field(f.type, pf, "_masked", cur_pkg, lines, "            ")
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
            _emit_read_field(f.type, f.name, f"value.{_pascal(f.name)}", None, cur_pkg, lines, "        ")
    else:
        assert isinstance(d, MessageDecl)
        lines += [
            "        if ((_err = r.ReadBool(out bool _masked)) != BistroError.Ok) return _err;",
            "        ulong _mask = ulong.MaxValue;",
        ]
        if d.mask_bits == 1:
            lines.append("        if (_masked) _mask = 0;")
        else:
            lines.append(f"        if (_masked && (_err = r.ReadUBits({d.mask_bits}, out _mask)) != BistroError.Ok) return _err;")
        for f in d.fields:
            pf = _pascal(f.name)
            if not f.maskable:
                _emit_read_field(f.type, f.name, f"value.{pf}", None, cur_pkg, lines, "        ")
            else:
                assert f.mask_index is not None
                lines.append(f"        if ((_mask & (1UL << {f.mask_index})) != 0) {{")
                _emit_read_field(f.type, f.name, f"value.{pf}", "_masked", cur_pkg, lines, "            ")
                lines.append("        }")
    lines += ["        return _err;", "    }", ""]

    _emit_top_codec_methods(cs_name, lines)
    lines.append("")

    # IEquatable<T>
    if not d.fields:
        lines.append(f"    public readonly bool Equals({cs_name} other) => true;")
    else:
        eq_expr = " && ".join(f"{_pascal(f.name)} == other.{_pascal(f.name)}" for f in d.fields)
        lines.append(f"    public readonly bool Equals({cs_name} other) => {eq_expr};")
    _emit_equatable_tail(cs_name, lines)
    lines += ["}", ""]


def _emit_union(d: UnionDecl, cur_pkg: str, lines: list[str]) -> None:
    _check_cs_members(
        d,
        [(v.name, v.type.array_kind != "none") for v in d.variants if v.type is not None],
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

    _emit_inline_buffers([(v.name, v.type) for v in payload_variants if v.type is not None], cur_pkg, lines)

    if has_payload:
        lines += [
            "    [StructLayout(LayoutKind.Explicit)]",
            "    private struct Variants",
            "    {",
        ]
        for v in payload_variants:
            assert v.type is not None
            lines.append(f"        [FieldOffset(0)] public {_field_cs_type(v.type, v.name, cur_pkg)} {_pascal(v.name)};")
        lines += [
            "    }",
            "",
            "    private Variants _v;",
        ]
    lines.append("    public Tag Kind;")
    if has_payload:
        lines.append("")
        for v in payload_variants:
            assert v.type is not None
            pv = _pascal(v.name)
            lines.append(f"    [UnscopedRef] public ref {_field_cs_type(v.type, v.name, cur_pkg)} {pv} => ref _v.{pv};")
    lines.append("")

    # Factory methods
    for v in d.variants:
        pv = _pascal(v.name)
        if v.type is None:
            lines.append(f"    public static {cs_name} From{pv}() => new() {{ Kind = Tag.{pv} }};")
        else:
            ft = _field_cs_type(v.type, v.name, cur_pkg)
            lines.append(
                f"    public static {cs_name} From{pv}({ft} value) "
                f"{{ {cs_name} _u = default; _u.Kind = Tag.{pv}; _u._v.{pv} = value; return _u; }}"
            )
    lines.append("")

    # MeasureBits
    lines += ["    internal readonly int MeasureBits()", "    {", f"        int _bits = {d.tag_bits};", "        switch (Kind) {"]
    for v in d.variants:
        pv = _pascal(v.name)
        lines.append(f"            case Tag.{pv}:")
        if v.type is not None:
            _emit_measure_field(v.type, f"_v.{pv}", None, lines, "                ", "_bits")
        lines.append("                break;")
    lines += ["        }", "        return _bits;", "    }", ""]

    # WriteTo
    lines += ["    internal readonly BistroError WriteTo(ref BitWriter w)", "    {", "        BistroError _err = BistroError.Ok;"]
    if d.tag_bits > 0:
        lines.append(f"        if ((uint)Kind >= {len(d.variants)}u) return BistroError.OutOfRange;")
        lines.append(f"        if ((_err = w.WriteUBits((ulong)Kind, {d.tag_bits})) != BistroError.Ok) return _err;")
    lines.append("        switch (Kind) {")
    for v in d.variants:
        pv = _pascal(v.name)
        lines.append(f"            case Tag.{pv}:")
        if v.type is not None:
            _emit_write_field(v.type, f"_v.{pv}", None, cur_pkg, lines, "                ")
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
        lines.append("        value.Kind = (Tag)_tag;")
    else:
        lines.append("        value.Kind = (Tag)0;")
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
            lines.append(f"            Tag.{pv} => _v.{pv} == other._v.{pv},")
    lines += [
        "            _ => false,",
        "        };",
        "    }",
    ]
    _emit_equatable_tail(cs_name, lines)
    lines += ["}", ""]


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
    if sf.path == unit.root.path or sf.consts:
        lines += [
            "public static partial class BistroSchema",
            "{",
        ]
        if sf.path == unit.root.path:
            lines.append(f"    public const uint SchemaHash = 0x{unit.schema_hash:08X}u;")
        for c in sf.consts:
            cname = _pascal(c.name)
            if cname == "SchemaHash" or cname in _CS_KEYWORDS:
                raise BistroError(f"C# const name collision on {cname!r} in {c.fqn}", c.loc)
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
        elif isinstance(d, (StructDecl, MessageDecl)):
            _emit_struct_or_message(d, sf.package, decl_align, strict_order, lines)
        elif isinstance(d, UnionDecl):
            _emit_union(d, sf.package, lines)

    return "\n".join(lines)


def generate(unit: CompiledUnit, out_dir: Path, *, strict_order: bool = False) -> list[Path]:
    decl_align = _compute_decl_alignments(unit)
    written: list[Path] = []
    for sf in unit.files.values():
        rel = sf.rel_path or Path(sf.path.name)
        out_path = out_dir / rel.with_name(f"{_pascal(rel.stem)}.Bistro.g.cs")
        write_if_changed(out_path, _emit_file(unit, sf, decl_align, strict_order))
        written.append(out_path)
    return written
