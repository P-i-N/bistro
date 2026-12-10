"""bistroc_generator_csharp - C# (.NET 8+, zero-alloc Span<byte>) generator."""

from __future__ import annotations

from pathlib import Path

from bistroc import (
    BistroError,
    CompiledUnit,
    Decl,
    EnumDecl,
    MessageDecl,
    SchemaFile,
    StructDecl,
    TypeRef,
    UnionDecl,
    VARINT_BYTES,
    ceil_log2,
    max_bytes,
    parse_fixed_prim,
)

_CS_RESERVED_MEMBERS = {
    "MaxBits",
    "MaxBytes",
    "SchemaHash",
    "IsZero",
    "MeasureBits",
    "ComputeModes",
    "WriteTo",
    "ReadFrom",
    "Encode",
    "Decode",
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


def _ns_cs(pkg: str) -> str:
    return ".".join(_pascal(p) for p in pkg.split("."))


def _fqn_cs(d: Decl, cur_pkg: str) -> str:
    cs_name = _pascal(d.name)
    return cs_name if d.package == cur_pkg else f"global::{_ns_cs(d.package)}.{cs_name}"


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


def _buf_name(field_name: str) -> str:
    return f"{_pascal(field_name)}Buf"


def _field_cs_type(t: TypeRef, field_name: str, cur_pkg: str) -> str:
    if t.base == "bytes":
        inner = f"BistroBytes<{_buf_name(field_name)}>"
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
        return f"({expr} == (Half)0)"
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


def _emit_measure_field(t: TypeRef, expr: str, masked_nonopt_bounded: bool, lines: list[str], ind: str, acc: str) -> None:
    if t.optional:
        if not masked_nonopt_bounded:
            lines.append(f"{ind}{acc} += 1;")
        lines.append(f"{ind}if ({expr}.HasValue) {{")
        lines.append(f"{ind}    var _v = {expr}.GetValueOrDefault();")
        inner = TypeRef(base=t.base, array_kind=t.array_kind, array_size=t.array_size, optional=False, resolved=t.resolved)
        _emit_measure_field(inner, "_v", False, lines, ind + "    ", acc)
        lines.append(f"{ind}}}")
        return

    if t.base == "bytes":
        assert t.array_size is not None
        len_bits = ceil_log2(t.array_size) if masked_nonopt_bounded else t.array_size.bit_length()
        lines.append(f"{ind}{acc} += {len_bits} + {expr}.Count * 8;")
        return

    if t.array_kind == "bounded":
        assert t.array_size is not None
        len_bits = ceil_log2(t.array_size) if masked_nonopt_bounded else t.array_size.bit_length()
        lines.append(f"{ind}{acc} += {len_bits};")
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


def _emit_write_field(t: TypeRef, expr: str, masked_mode: bool, cur_pkg: str, lines: list[str], ind: str) -> None:
    if t.optional:
        if not masked_mode:
            lines.append(f"{ind}if ((_err = w.WriteBool({expr}.HasValue)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}if ({expr}.HasValue) {{")
            lines.append(f"{ind}    var _v = {expr}.GetValueOrDefault();")
            inner = TypeRef(base=t.base, array_kind=t.array_kind, array_size=t.array_size, optional=False, resolved=t.resolved)
            _emit_write_field(inner, "_v", False, cur_pkg, lines, ind + "    ")
            lines.append(f"{ind}}}")
        else:
            lines.append(f"{ind}{{")
            lines.append(f"{ind}    var _v = {expr}.GetValueOrDefault();")
            inner = TypeRef(base=t.base, array_kind=t.array_kind, array_size=t.array_size, optional=False, resolved=t.resolved)
            _emit_write_field(inner, "_v", False, cur_pkg, lines, ind + "    ")
            lines.append(f"{ind}}}")
        return

    if t.base == "bytes":
        assert t.array_size is not None
        len_bits = ceil_log2(t.array_size) if masked_mode else t.array_size.bit_length()
        off = 1 if masked_mode else 0
        lines.append(
            f"{ind}if ((_err = w.WriteBytes({expr}.AsReadOnlySpan(), {t.array_size}, {len_bits}, {off})) != BistroError.Ok) return _err;"
        )
        return

    if t.array_kind == "bounded":
        assert t.array_size is not None
        len_bits = ceil_log2(t.array_size) if masked_mode else t.array_size.bit_length()
        lines.append(f"{ind}{{")
        lines.append(f"{ind}    var _sp = {expr}.AsReadOnlySpan();")
        lines.append(f"{ind}    if (_sp.Length < {1 if masked_mode else 0} || _sp.Length > {t.array_size}) return BistroError.OutOfRange;")
        if len_bits > 0:
            val_expr = "(ulong)(_sp.Length - 1)" if masked_mode else "(ulong)_sp.Length"
            lines.append(f"{ind}    if ((_err = w.WriteUBits({val_expr}, {len_bits})) != BistroError.Ok) return _err;")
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


def _emit_read_field(t: TypeRef, field_name: str, target: str, masked_mode: bool, cur_pkg: str, lines: list[str], ind: str) -> None:
    if t.optional:
        inner = TypeRef(base=t.base, array_kind=t.array_kind, array_size=t.array_size, optional=False, resolved=t.resolved)
        inner_t = _field_cs_type(inner, field_name, cur_pkg)
        if not masked_mode:
            lines.append(f"{ind}{{")
            lines.append(f"{ind}    if ((_err = r.ReadBool(out bool _has)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    if (_has) {{")
            lines.append(f"{ind}        {inner_t} _tmp = default;")
            _emit_read_field(inner, field_name, "_tmp", False, cur_pkg, lines, ind + "        ")
            lines.append(f"{ind}        {target} = _tmp;")
            lines.append(f"{ind}    }}")
            lines.append(f"{ind}}}")
        else:
            lines.append(f"{ind}{{")
            lines.append(f"{ind}    {inner_t} _tmp = default;")
            _emit_read_field(inner, field_name, "_tmp", False, cur_pkg, lines, ind + "    ")
            lines.append(f"{ind}    {target} = _tmp;")
            lines.append(f"{ind}}}")
        return

    if t.base == "bytes":
        assert t.array_size is not None
        len_bits = ceil_log2(t.array_size) if masked_mode else t.array_size.bit_length()
        off = 1 if masked_mode else 0
        lines += [
            f"{ind}{{",
            f"{ind}    if ((_err = r.ReadBytes({target}.AsWritableSpan(), {t.array_size}, {len_bits}, {off}, out int _bcnt)) != BistroError.Ok) return _err;",
            f"{ind}    {target}.Count = _bcnt;",
            f"{ind}}}",
        ]
        return

    if t.array_kind == "bounded":
        assert t.array_size is not None
        len_bits = ceil_log2(t.array_size) if masked_mode else t.array_size.bit_length()
        lines.append(f"{ind}{{")
        if len_bits > 0:
            lines.append(f"{ind}    if ((_err = r.ReadUBits({len_bits}, out ulong _rl)) != BistroError.Ok) return _err;")
            lines.append(f"{ind}    int _len = (int)_rl + {1 if masked_mode else 0};")
        else:
            lines.append(f"{ind}    int _len = {1 if masked_mode else 0};")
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
        seen.update({"Tag", "Kind"})
    for rname, is_array in raw_names:
        pname = _pascal(rname)
        if pname in seen:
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
            elem_t = _base_cs_type(t, cur_pkg)
            lines += [
                f"    [InlineArray({t.array_size})]",
                f"    public struct {_buf_name(fname)} {{ private {elem_t} _e0; }}",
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


def _emit_struct_or_message(d: StructDecl | MessageDecl, cur_pkg: str, lines: list[str]) -> None:
    _check_cs_members(d, [(f.name, f.type.array_kind != "none") for f in d.fields])
    is_msg = isinstance(d, MessageDecl) and d.mask_bits > 0
    cs_name = _pascal(d.name)
    lines += [
        f"public struct {cs_name} : IBistroCodec<{cs_name}>",
        "{",
        f"    public const uint SchemaHash = 0x{d.schema_hash:08X}u;",
        f"    public const int MaxBits = {d.max_bits};",
        f"    public const int MaxBytes = {max_bytes(d.max_bits)};",
        "",
    ]
    _emit_inline_buffers([(f.name, f.type) for f in d.fields], cur_pkg, lines)
    for f in d.fields:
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

    # MeasureBits
    if not is_msg:
        lines += ["    internal readonly int MeasureBits()", "    {", "        int _bits = 0;"]
        for f in d.fields:
            _emit_measure_field(f.type, _pascal(f.name), False, lines, "        ", "_bits")
        lines += ["        return _bits;", "    }", ""]
    else:
        assert isinstance(d, MessageDecl)
        lines += [
            "    private readonly void ComputeModes(out int fullBits, out int maskedBits, out ulong mask)",
            "    {",
            "        fullBits = 1;",
            f"        maskedBits = 1 + {d.mask_bits};",
            "        mask = 0;",
        ]
        for idx, f in enumerate(d.fields):
            pf = _pascal(f.name)
            _emit_measure_field(f.type, pf, False, lines, "        ", "fullBits")
            if not f.maskable:
                _emit_measure_field(f.type, pf, False, lines, "        ", "maskedBits")
            else:
                assert f.mask_index is not None
                zv = f"_zf{idx}"
                _emit_is_zero_var(f.type, pf, zv, lines, "        ")
                lines.append(f"        if (!{zv}) {{")
                lines.append(f"            mask |= 1UL << {f.mask_index};")
                _emit_measure_field(f.type, pf, True, lines, "            ", "maskedBits")
                lines.append("        }")
        lines += [
            "    }",
            "",
            "    internal readonly int MeasureBits()",
            "    {",
            "        ComputeModes(out int fullBits, out int maskedBits, out _);",
            "        return maskedBits < fullBits ? maskedBits : fullBits;",
            "    }",
            "",
        ]

    # WriteTo
    lines += ["    internal readonly BistroError WriteTo(ref BitWriter w)", "    {", "        BistroError _err = BistroError.Ok;"]
    if not is_msg:
        for f in d.fields:
            _emit_write_field(f.type, _pascal(f.name), False, cur_pkg, lines, "        ")
    else:
        assert isinstance(d, MessageDecl)
        lines += [
            "        ComputeModes(out int fullBits, out int maskedBits, out ulong mask);",
            "        if (maskedBits < fullBits) {",
            "            if ((_err = w.WriteBool(true)) != BistroError.Ok) return _err;",
            f"            if ((_err = w.WriteUBits(mask, {d.mask_bits})) != BistroError.Ok) return _err;",
        ]
        for f in d.fields:
            pf = _pascal(f.name)
            if not f.maskable:
                _emit_write_field(f.type, pf, False, cur_pkg, lines, "            ")
            else:
                assert f.mask_index is not None
                lines.append(f"            if ((mask & (1UL << {f.mask_index})) != 0) {{")
                _emit_write_field(f.type, pf, True, cur_pkg, lines, "                ")
                lines.append("            }")
        lines += [
            "        } else {",
            "            if ((_err = w.WriteBool(false)) != BistroError.Ok) return _err;",
        ]
        for f in d.fields:
            _emit_write_field(f.type, _pascal(f.name), False, cur_pkg, lines, "            ")
        lines.append("        }")
    lines += ["        return _err;", "    }", ""]

    # ReadFrom
    lines += [
        f"    internal static BistroError ReadFrom(ref BitReader r, out {cs_name} value)",
        "    {",
        "        value = default;",
        "        BistroError _err = BistroError.Ok;",
    ]
    if not is_msg:
        for f in d.fields:
            _emit_read_field(f.type, f.name, f"value.{_pascal(f.name)}", False, cur_pkg, lines, "        ")
    else:
        assert isinstance(d, MessageDecl)
        lines += [
            "        if ((_err = r.ReadBool(out bool _masked)) != BistroError.Ok) return _err;",
            "        if (_masked) {",
            f"            if ((_err = r.ReadUBits({d.mask_bits}, out ulong mask)) != BistroError.Ok) return _err;",
        ]
        for f in d.fields:
            pf = _pascal(f.name)
            if not f.maskable:
                _emit_read_field(f.type, f.name, f"value.{pf}", False, cur_pkg, lines, "            ")
            else:
                assert f.mask_index is not None
                lines.append(f"            if ((mask & (1UL << {f.mask_index})) != 0) {{")
                _emit_read_field(f.type, f.name, f"value.{pf}", True, cur_pkg, lines, "                ")
                lines.append("            }")
        lines += ["        } else {"]
        for f in d.fields:
            _emit_read_field(f.type, f.name, f"value.{_pascal(f.name)}", False, cur_pkg, lines, "            ")
        lines.append("        }")
    lines += ["        return _err;", "    }", ""]

    _emit_top_codec_methods(cs_name, lines)
    lines += ["}", ""]


def _emit_union(d: UnionDecl, cur_pkg: str, lines: list[str]) -> None:
    _check_cs_members(
        d,
        [(v.name, v.type.array_kind != "none") for v in d.variants if v.type is not None],
    )
    tag_t = _uint_cs(max(d.tag_bits, 1))
    cs_name = _pascal(d.name)
    lines += [
        f"public struct {cs_name} : IBistroCodec<{cs_name}>",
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

    _emit_inline_buffers([(v.name, v.type) for v in d.variants if v.type is not None], cur_pkg, lines)

    lines.append("    public Tag Kind;")
    for v in d.variants:
        if v.type is not None:
            lines.append(f"    public {_field_cs_type(v.type, v.name, cur_pkg)} {_pascal(v.name)};")
    lines.append("")

    # Factory methods
    for v in d.variants:
        pv = _pascal(v.name)
        if v.type is None:
            lines.append(f"    public static {cs_name} From{pv}() => new() {{ Kind = Tag.{pv} }};")
        else:
            ft = _field_cs_type(v.type, v.name, cur_pkg)
            lines.append(f"    public static {cs_name} From{pv}({ft} value) => new() {{ Kind = Tag.{pv}, {pv} = value }};")
    lines.append("")

    # MeasureBits
    lines += ["    internal readonly int MeasureBits()", "    {", f"        int _bits = {d.tag_bits};", "        switch (Kind) {"]
    for v in d.variants:
        pv = _pascal(v.name)
        lines.append(f"            case Tag.{pv}:")
        if v.type is not None:
            _emit_measure_field(v.type, pv, False, lines, "                ", "_bits")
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
            _emit_write_field(v.type, pv, False, cur_pkg, lines, "                ")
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
            _emit_read_field(v.type, v.name, f"value.{pv}", False, cur_pkg, lines, "                ")
        lines.append("                break;")
    lines += ["        }", "        return _err;", "    }", ""]

    _emit_top_codec_methods(cs_name, lines)
    lines += ["}", ""]


def _emit_file(unit: CompiledUnit, sf: SchemaFile) -> str:
    file_decl_fqns = {d.fqn for d in sf.decls}
    ordered_decls = [d for d in unit.topo_order if d.fqn in file_decl_fqns]

    lines: list[str] = [
        "// Generated by bistroc (BISTRO v1). Do not edit.",
        "#nullable enable",
        "",
        "using System;",
        "using System.Runtime.CompilerServices;",
        "using Bistro;",
        "",
        f"namespace {_ns_cs(sf.package)};",
        "",
    ]
    if sf.path == unit.root.path:
        lines += [
            "public static class BistroSchema",
            "{",
            f"    public const uint SchemaHash = 0x{unit.schema_hash:08X}u;",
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
            _emit_struct_or_message(d, sf.package, lines)
        elif isinstance(d, UnionDecl):
            _emit_union(d, sf.package, lines)

    return "\n".join(lines)


def generate(unit: CompiledUnit, out_dir: Path) -> list[Path]:
    written: list[Path] = []
    for sf in unit.files.values():
        rel = sf.rel_path or Path(sf.path.name)
        out_path = out_dir / rel.with_name(f"{_pascal(rel.stem)}.Bistro.g.cs")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(_emit_file(unit, sf), encoding="utf-8")
        written.append(out_path)
    return written
