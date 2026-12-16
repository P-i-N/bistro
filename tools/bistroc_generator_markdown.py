"""bistroc_generator_markdown - Clean Markdown documentation generator for BISTRO v1 schemas."""

from __future__ import annotations

import os
from pathlib import Path

from bistroc import (
    BistroError,
    CompiledUnit,
    EnumDecl,
    Field,
    FlagsDecl,
    FLOAT_BITS,
    MessageDecl,
    SchemaFile,
    StructDecl,
    TypeRef,
    UnionDecl,
    VARINT_BYTES,
    max_bytes,
    parse_fixed_prim,
    parse_qnorm_prim,
    type_max_bits,
    write_if_changed,
)


def _out_rel_md(sf: SchemaFile) -> Path:
    rel = sf.rel_path or Path(sf.path.name)
    return rel.with_suffix(".bistro.md")


def _anchor(name: str) -> str:
    return name.lower()


def _rel_link(from_sf: SchemaFile, to_sf: SchemaFile, anchor: str | None = None) -> str:
    if from_sf.path == to_sf.path:
        return f"#{anchor}" if anchor else ""
    from_dir = _out_rel_md(from_sf).parent
    target = _out_rel_md(to_sf)
    rel = os.path.relpath(target.as_posix(), from_dir.as_posix()).replace("\\", "/")
    return f"{rel}#{anchor}" if anchor else rel


def _md_escape_cell(text: str) -> str:
    if not text:
        return "—"
    lines = [ln.strip().replace("|", "\\|") for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    return "<br>".join(lines) if lines else "—"


def _md_first_line(text: str) -> str:
    if not text:
        return "—"
    for ln in text.splitlines():
        s = ln.strip()
        if s:
            return s.replace("|", "\\|")
    return "—"


def _fmt_bits_short(lo: int, hi: int) -> str:
    return f"`{lo}b`" if lo == hi else f"`{lo}..{hi}b`"


def _fmt_bits_bytes(lo: int, hi: int) -> str:
    lo_b, hi_b = max_bytes(lo), max_bytes(hi)
    if lo == hi:
        unit_b = "byte" if hi_b == 1 else "bytes"
        return f"`{lo}b` ({hi_b} {unit_b})"
    if lo_b == hi_b:
        unit_b = "byte" if hi_b == 1 else "bytes"
        return f"`{lo}..{hi}b` ({hi_b} {unit_b})"
    return f"`{lo}..{hi}b` ({lo_b}..{hi_b} bytes)"


def _compute_min_bits(unit: CompiledUnit) -> dict[str, int]:
    decl_min: dict[str, int] = {}

    def base_min(t: TypeRef) -> int:
        if t.resolved is not None:
            return decl_min[t.resolved.fqn]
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
        assert fp is not None
        return fp[1]

    def type_min(t: TypeRef) -> int:
        if t.optional:
            return 1
        if t.array_kind == "bounded":
            return t.length_bits(False)
        elem = 1 if (t.elem_optional or t.sparse) else base_min(t)
        if t.array_kind == "fixed":
            assert t.array_size is not None
            return t.array_size * elem
        return elem

    def member_min(f: Field) -> int:
        if f.kind == "reserved":
            return f.reserved_bits
        if f.kind == "align":
            return 0
        if f.kind in ("bit", "byte"):
            return f.const_bits
        assert f.type is not None
        return type_min(f.type)

    for d in unit.topo_order:
        if isinstance(d, EnumDecl):
            decl_min[d.fqn] = 8 if d.is_varint else d.width
        elif isinstance(d, FlagsDecl):
            decl_min[d.fqn] = d.width
        elif isinstance(d, StructDecl):
            decl_min[d.fqn] = sum(member_min(f) for f in d.fields)
        elif isinstance(d, MessageDecl):
            hdr = 1 if d.mask_bits > 0 else 0
            m0 = hdr + sum(member_min(f) for f in d.fields)
            if d.mask_bits == 0:
                decl_min[d.fqn] = m0
            else:
                mask_w = 0 if d.mask_bits == 1 else d.mask_bits
                m1 = 1 + mask_w + sum(member_min(f) for f in d.fields if not f.maskable)
                decl_min[d.fqn] = min(m0, m1)
        elif isinstance(d, UnionDecl):
            decl_min[d.fqn] = d.tag_bits + min(
                (type_min(v.type) if v.type is not None else 0) for v in d.variants
            )

    return decl_min


def _type_min_bits(t: TypeRef, decl_min: dict[str, int]) -> int:
    if t.optional:
        return 1
    if t.array_kind == "bounded":
        return t.length_bits(False)
    if t.elem_optional or t.sparse:
        elem = 1
    elif t.resolved is not None:
        elem = decl_min[t.resolved.fqn]
    else:
        b = t.base
        if b == "bool":
            elem = 1
        elif b in ("bytes", "string"):
            elem = 8
        elif b == "int":
            elem = t.range_width
        elif b == "fixed":
            elem = t.fixed_width
        elif parse_qnorm_prim(b) is not None:
            elem = t.qnorm_width
        elif b in FLOAT_BITS:
            elem = FLOAT_BITS[b]
        elif b in VARINT_BYTES:
            elem = 8
        else:
            fp = parse_fixed_prim(b)
            assert fp is not None
            elem = fp[1]
    if t.array_kind == "fixed":
        assert t.array_size is not None
        return t.array_size * elem
    return elem


def _base_type_str(t: TypeRef) -> str:
    b = t.base
    if b == "int":
        return f"int<{t.range_min}, {t.range_max}>"
    if b == "fixed":
        return f"fixed<{t.fixed_min_dec}, {t.fixed_max_dec}, {t.fixed_step_dec}>"
    if parse_qnorm_prim(b) is not None:
        return f"{b}<{t.qnorm_min:g}, {t.qnorm_max:g}>"
    if b == "ubits8":
        return "uint8"
    if b == "sbits8":
        return "int8"
    return b


def _format_type_md(t: TypeRef, sf: SchemaFile, fbd: dict[str, SchemaFile]) -> str:
    arr_suffix = ""
    if t.array_kind == "fixed":
        arr_suffix = f"[{t.array_size}]"
    elif t.array_kind == "bounded":
        arr_suffix = f"[..{t.array_size}]"

    if t.resolved is not None:
        target_sf = fbd[t.resolved.fqn]
        display = t.resolved.name if target_sf.path == sf.path else t.resolved.fqn
        link = _rel_link(sf, target_sf, _anchor(t.resolved.name))
        base_md = f"[`{display}`]({link})"
    else:
        base_md = f"`{_base_type_str(t)}`"

    if t.parenthesized_elem or t.elem_optional:
        outer_mods = ["optional"] if t.optional else []
        inner_mods = [
            m for m, on in (("optional", t.elem_optional), ("sparse", t.sparse), ("clamped", t.clamped)) if on
        ]
        outer_pfx = f"`{' '.join(outer_mods)}` " if outer_mods else ""
        inner_pfx = f"`{' '.join(inner_mods)}` " if inner_mods else ""
        return f"{outer_pfx}({inner_pfx}{base_md})`{arr_suffix}`" if arr_suffix else f"{outer_pfx}({inner_pfx}{base_md})"

    mods = [
        m
        for m, on in (
            ("optional", t.optional),
            ("sparse", t.sparse),
            ("clamped", t.clamped),
        )
        if on
    ]
    if t.resolved is None:
        pfx = f"{' '.join(mods)} " if mods else ""
        return f"`{pfx}{_base_type_str(t)}{arr_suffix}`"

    pfx = f"`{' '.join(mods)}` " if mods else ""
    sfx = f"`{arr_suffix}`" if arr_suffix else ""
    return f"{pfx}{base_md}{sfx}"


def _fmt_const_value(val: int) -> str:
    if val >= 16:
        return f"`{val}` (`0x{val:X}`)"
    return f"`{val}`"


def _emit_decl_doc(doc: str, lines: list[str]) -> None:
    if not doc:
        return
    lines.append("")
    for ln in doc.splitlines():
        lines.append(f"> {ln}" if ln.strip() else ">")


def _emit_enum(d: EnumDecl, decl_min: dict[str, int], lines: list[str]) -> None:
    lo, hi = decl_min[d.fqn], d.max_bits
    enc = "ZigZag LEB128" if (d.is_varint and d.is_signed) else ("LEB128" if d.is_varint else "fixed")
    lines += [
        f"## {d.name}",
        "",
        f"**Kind:** `enum` · **Underlying:** `{d.base_type}` ({enc}) · "
        f"**Wire:** {_fmt_bits_bytes(lo, hi)} · **SchemaHash:** `0x{d.schema_hash:08X}`",
    ]
    _emit_decl_doc(d.doc, lines)
    lines += [
        "",
        "| Enumerator | Value | Description |",
        "| :--- | ---: | :--- |",
    ]
    for it in d.items:
        lines.append(f"| `{it.name}` | `{it.value}` | {_md_escape_cell(it.doc)} |")
    lines.append("")


def _emit_flags(d: FlagsDecl, decl_min: dict[str, int], lines: list[str]) -> None:
    lo, hi = decl_min[d.fqn], d.max_bits
    hex_w = max(2, (d.width + 3) // 4)
    lines += [
        f"## {d.name}",
        "",
        f"**Kind:** `flags` · **Underlying:** `{d.base_type}` · "
        f"**Valid Mask:** `0x{d.valid_mask:0{hex_w}X}` · "
        f"**Wire:** {_fmt_bits_bytes(lo, hi)} · **SchemaHash:** `0x{d.schema_hash:08X}`",
    ]
    _emit_decl_doc(d.doc, lines)
    lines += [
        "",
        "| Flag | Bit | Mask | Description |",
        "| :--- | ---: | :--- | :--- |",
    ]
    for it in d.items:
        mask_val = 1 << it.bit
        lines.append(
            f"| `{it.name}` | `{it.bit}` | `0x{mask_val:0{hex_w}X}` | {_md_escape_cell(it.doc)} |"
        )
    lines.append("")


def _emit_struct_or_message(
    d: StructDecl | MessageDecl,
    sf: SchemaFile,
    fbd: dict[str, SchemaFile],
    decl_min: dict[str, int],
    lines: list[str],
) -> None:
    is_msg = isinstance(d, MessageDecl)
    kind = "message" if is_msg else "struct"
    lo, hi = decl_min[d.fqn], d.max_bits
    meta = [
        f"**Kind:** `{kind}`",
        f"**Wire:** {_fmt_bits_bytes(lo, hi)}",
    ]
    if is_msg:
        if d.mask_bits == 0:
            meta.append("**Header:** `0b` (wire-identical to `struct`)")
        elif d.mask_bits == 1:
            meta.append("**Header:** `1b` mode (0 mask bits)")
        else:
            meta.append(f"**Header:** `1b` mode + `{d.mask_bits}b` mask")
    if d.can_be_zero:
        meta.append(f"**Zeroable:** Yes (`{d.zero_bits}b`)")
    else:
        meta.append("**Zeroable:** No")
    meta.append(f"**SchemaHash:** `0x{d.schema_hash:08X}`")

    lines += [f"## {d.name}", "", " · ".join(meta)]
    _emit_decl_doc(d.doc, lines)
    lines.append("")

    if not d.fields:
        lines += ["*No members (`0b` wire payload).*", ""]
        return

    lines += [
        "| Member | Type | Bits | Description |",
        "| :--- | :--- | :---: | :--- |",
    ]
    for f in d.fields:
        if f.kind == "reserved":
            lines.append(
                f"| *reserved* | `reserved {f.reserved_bits}` | `{f.reserved_bits}b` | {_md_escape_cell(f.doc)} |"
            )
        elif f.kind == "align":
            lines.append(
                f"| *align* | `align {f.align_bits}` | `0..{f.align_bits - 1}b` | {_md_escape_cell(f.doc)} |"
            )
        elif f.kind == "bit":
            vals = ", ".join(str(v) for v in f.const_values)
            lines.append(
                f"| *bit* | `bit {vals}` | `{f.const_bits}b` | {_md_escape_cell(f.doc)} |"
            )
        elif f.kind == "byte":
            vals = ", ".join(f"0x{v:02X}" for v in f.const_values)
            lines.append(
                f"| *byte* | `byte {vals}` | `{f.const_bits}b` | {_md_escape_cell(f.doc)} |"
            )
        else:
            assert f.type is not None
            f_min = _type_min_bits(f.type, decl_min)
            f_max = type_max_bits(f.type)
            t_md = _format_type_md(f.type, sf, fbd)
            lines.append(
                f"| `{f.name}` | {t_md} | {_fmt_bits_short(f_min, f_max)} | {_md_escape_cell(f.doc)} |"
            )
    lines.append("")


def _emit_union(
    d: UnionDecl,
    sf: SchemaFile,
    fbd: dict[str, SchemaFile],
    decl_min: dict[str, int],
    lines: list[str],
) -> None:
    lo, hi = decl_min[d.fqn], d.max_bits
    lines += [
        f"## {d.name}",
        "",
        f"**Kind:** `union` · **Variants:** `{len(d.variants)}` (`{d.tag_bits}b` tag) · "
        f"**Wire:** {_fmt_bits_bytes(lo, hi)} · **SchemaHash:** `0x{d.schema_hash:08X}`",
    ]
    _emit_decl_doc(d.doc, lines)
    lines += [
        "",
        "| Tag | Variant | Type | Payload Bits | Total Bits | Description |",
        "| ---: | :--- | :--- | :---: | :---: | :--- |",
    ]
    for idx, v in enumerate(d.variants):
        if v.type is None:
            lines.append(
                f"| `{idx}` | `{v.name}` | *(unit)* | `0b` | `{d.tag_bits}b` | {_md_escape_cell(v.doc)} |"
            )
        else:
            p_min = _type_min_bits(v.type, decl_min)
            p_max = type_max_bits(v.type)
            t_md = _format_type_md(v.type, sf, fbd)
            lines.append(
                f"| `{idx}` | `{v.name}` | {t_md} | {_fmt_bits_short(p_min, p_max)} | "
                f"{_fmt_bits_short(d.tag_bits + p_min, d.tag_bits + p_max)} | {_md_escape_cell(v.doc)} |"
            )
    lines.append("")


def _emit_file(unit: CompiledUnit, sf: SchemaFile, fbd: dict[str, SchemaFile], decl_min: dict[str, int]) -> str:
    src_name = (sf.rel_path or Path(sf.path.name)).as_posix()
    lines: list[str] = [
        "<!-- Generated by bistroc (BISTRO v1). Do not edit. -->",
        "",
        f"# Package `{sf.package}`",
        "",
    ]

    if sf.doc:
        lines += [sf.doc, ""]

    meta_rows = [
        f"- **Source:** `{src_name}`",
        f"- **Package:** `{sf.package}`",
    ]
    if sf.path == unit.root.path:
        meta_rows.append(f"- **Unit SchemaHash:** `0x{unit.schema_hash:08X}`")
    if sf.resolved_imports:
        imp_links = []
        for imp_path in sf.resolved_imports:
            imp_sf = unit.files[imp_path]
            imp_label = (imp_sf.rel_path or Path(imp_sf.path.name)).as_posix()
            imp_links.append(f"[`{imp_label}`]({_rel_link(sf, imp_sf)})")
        meta_rows.append(f"- **Imports:** {', '.join(imp_links)}")
    lines += meta_rows + [""]

    if sf.decls:
        lines += [
            "## Overview",
            "",
            "| Type | Kind | Wire Size | SchemaHash | Description |",
            "| :--- | :--- | :---: | :--- | :--- |",
        ]
        for d in sf.decls:
            kind = type(d).__name__.removesuffix("Decl").lower()
            lo, hi = decl_min[d.fqn], d.max_bits
            lines.append(
                f"| [`{d.name}`](#{_anchor(d.name)}) | `{kind}` | {_fmt_bits_bytes(lo, hi)} | "
                f"`0x{d.schema_hash:08X}` | {_md_first_line(d.doc)} |"
            )
        lines.append("")

    if sf.consts:
        lines += [
            "## Constants",
            "",
            "| Name | Value | Description |",
            "| :--- | :--- | :--- |",
        ]
        for c in sf.consts:
            lines.append(
                f"| `{c.name}` | {_fmt_const_value(c.value)} | {_md_escape_cell(c.doc)} |"
            )
        lines.append("")

    for d in sf.decls:
        if isinstance(d, EnumDecl):
            _emit_enum(d, decl_min, lines)
        elif isinstance(d, FlagsDecl):
            _emit_flags(d, decl_min, lines)
        elif isinstance(d, (StructDecl, MessageDecl)):
            _emit_struct_or_message(d, sf, fbd, decl_min, lines)
        elif isinstance(d, UnionDecl):
            _emit_union(d, sf, fbd, decl_min, lines)

    return "\n".join(lines).rstrip() + "\n"


def generate(unit: CompiledUnit, out_dir: Path) -> list[Path]:
    seen_outs: dict[str, Path] = {}
    fbd: dict[str, SchemaFile] = {}
    for sf in unit.files.values():
        rel_key = _out_rel_md(sf).as_posix().lower()
        if rel_key in seen_outs and seen_outs[rel_key] != sf.path:
            raise BistroError(
                f"Conflicting Markdown output path for {sf.path.name!r} and {seen_outs[rel_key].name!r}",
                sf.package_loc,
            )
        seen_outs[rel_key] = sf.path
        for d in sf.decls:
            fbd[d.fqn] = sf

    decl_min = _compute_min_bits(unit)
    written: list[Path] = []
    for sf in unit.files.values():
        out_path = out_dir / _out_rel_md(sf)
        write_if_changed(out_path, _emit_file(unit, sf, fbd, decl_min))
        written.append(out_path)
    return written
