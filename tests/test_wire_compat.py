#!/usr/bin/env python3
"""Cross-language wire compatibility test: Python reference codec <-> C++23 runtime (<-> C#)."""

from __future__ import annotations

import argparse
import math
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path


def hex_array(data: bytes) -> str:
    return ", ".join(f"0x{b:02X}u" for b in data)


def hex_array_cs(data: bytes) -> str:
    return ", ".join(f"0x{b:02X}" for b in data)


def hex_array_js(data: bytes) -> str:
    return ", ".join(f"0x{b:02X}" for b in data)


def _detect_dotnet_tfm(dotnet: str) -> str:
    out = subprocess.check_output([dotnet, "--list-runtimes"], text=True)
    for line in out.splitlines():
        if line.startswith("Microsoft.NETCore.App "):
            ver = line.split()[1].split(".")[0]
            return f"net{ver}.0"
    return "net8.0"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cxx", required=True, help="C++23 compiler path")
    ap.add_argument("--repo", required=True, type=Path, help="Repository root")
    ap.add_argument("--dotnet", default=None, help="Optional dotnet CLI path for C# cross-checks")
    ap.add_argument("--node", default=None, help="Optional node CLI path for JavaScript cross-checks")
    args = ap.parse_args()

    repo = args.repo.resolve()
    sys.path.insert(0, str(repo / "tools"))
    import bistroc

    tmp = Path(tempfile.mkdtemp(prefix="bistro_wire_compat_"))
    try:
        out_cpp = tmp / "cpp"
        out_py = tmp / "py"
        out_cs = tmp / "cs"
        out_js = tmp / "js"
        bistroc_args = [
            str(repo / "tests" / "schemas" / "commands.bistro"),
            "-I", str(repo / "tests" / "schemas"),
            "--cpp-out", str(out_cpp),
            "--python-out", str(out_py),
        ]
        if args.dotnet:
            bistroc_args += ["--csharp-out", str(out_cs)]
        if args.node:
            bistroc_args += ["--js-out", str(out_js)]
        rc = bistroc.main(bistroc_args)
        assert rc == 0, f"bistroc failed: {rc}"

        # Verify write_if_changed preserves timestamps on identical regeneration
        common_hpp = out_cpp / "common.bistro.hpp"
        mtime_before = common_hpp.stat().st_mtime_ns
        assert bistroc.main(bistroc_args) == 0
        assert common_hpp.stat().st_mtime_ns == mtime_before, "write_if_changed should preserve mtime"

        sys.path.insert(0, str(out_py))
        import bistro_runtime as br
        import commands_bistro as cmd
        import common_bistro as cb

        assert cmd.MAX_VALUES == 16 and cb.MAC_LEN == 4

        # Verify Python float16 overflow parity (65520.0 -> +Inf 0x7C00) and wrong-length fixed array/bytes error
        ks_inf = cmd.KitchenSink(f16=65520.0)
        dec_inf, _ = cmd.KitchenSink.decode(ks_inf.encode())
        assert math.isinf(dec_inf.f16) and dec_inf.f16 > 0

        for bad_kwargs in ({"fixed_arr": [0, 0, 0]}, {"mac": b"\x01\x02"}):
            try:
                cmd.KitchenSink(**bad_kwargs).encode()
                raise AssertionError(f"Expected OUT_OF_RANGE for {bad_kwargs}")
            except br.BistroCodecError as exc:
                assert exc.code == br.BistroErrorCode.OUT_OF_RANGE

        # Build test vectors in Python and capture reference wire bytes.
        v_boot_full = cmd.BootloaderCommand(request_id=5, failed=True, cmd=cmd.Command.WRITE, param=0xA5).encode()
        v_boot_sparse = cmd.BootloaderCommand(request_id=5, failed=False, cmd=cmd.Command.VERSION, param=0).encode()
        v_boot_zero = cmd.BootloaderCommand().encode()

        v_device_typical = cmd.DeviceStatus(
            event_counter=42,
            accel=None,
            battery=0.5,
            load_pct=17,
            status_flags=1,
            last_event_delta=12,
            values=[],
        ).encode()
        # Near-zero qnorm4 (0.01 * 15 = 0.15 < 0.5 -> q == 0) must be zero-suppressed identically across languages!
        v_device_near_zero = cmd.DeviceStatus(
            battery=0.01,
            accel=cb.AccelVec(x=0.0, y=0.0, z=0.0),
        ).encode()
        assert len(cmd.DeviceStatus(battery=0.01).encode()) == 1
        v_device_full = cmd.DeviceStatus(
            event_counter=255,
            accel=cb.AccelVec(x=-1.0, y=0.0, z=1.0),
            battery=1.0,
            load_pct=200,
            status_flags=0xCAFE,
            last_event_delta=65535,
            values=[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
        ).encode()
        v_device_opt_a = cmd.DeviceStatus(
            event_counter=1,
            accel=None,
            battery=0.0,
            load_pct=0,
            status_flags=0,
            last_event_delta=0,
            values=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0],
        ).encode()

        v_pkt_ping = cmd.Packet(cmd.Packet.Tag.Ping, None).encode()
        v_pkt_boot = cmd.Packet(
            cmd.Packet.Tag.boot,
            cmd.BootloaderCommand(request_id=63, failed=True, cmd=cmd.Command.ERASE, param=0x11),
        ).encode()

        v_sink = cmd.KitchenSink(
            s16=-129,
            s32=-100000,
            u32=0x123456,
            u64=0x0102030405060708,
            s64=-9876543210123,
            f16=-3.5,
            f32=1.25,
            f64=-42.5,
            u5=0.5,
            s5=-0.5,
            u24=5.0,
            s24=-2.5,
            raw=bytes([0xDE, 0xAD, 0xBE, 0xEF]),
            mac=bytes([0x11, 0x22, 0x33, 0x44]),
            fixed_arr=[1, 2, 3, 7],
            opt_arr=[],
            opt_pkt=cmd.Packet(cmd.Packet.Tag.Ping, None),
            i8=-128,
            u1=1,
            u64_fixed=0xFEEDFACECAFEBEEF,
            s64_fixed=-(1 << 63),
            single_bounded=[9],
            dup=cmd.DuplicateTypes(cmd.DuplicateTypes.Tag.channel, 12),
        ).encode()

        v_sink_empty = cmd.KitchenSink().encode()

        v_nz_zero = cmd.NonZeroMessage(required_pkt=cmd.Packet.make_Ping(), tag_id=0).encode()
        assert len(v_nz_zero) == 1
        v_nz_full = cmd.NonZeroMessage(required_pkt=cmd.Packet.make_Ping(), tag_id=77).encode()

        v_unmasked_empty = cmd.UnmaskedMessage().encode()
        assert len(v_unmasked_empty) == 1
        v_unmasked_full = cmd.UnmaskedMessage(
            one_b=cb.OneBitStruct(flag=True),
            opt_u32=500,
            opt_like=[7],
            flag=True,
        ).encode()

        v_compound = cmd.CompoundArrays(
            fixed_vecs=[cb.AccelVec(x=-1.0, y=0.0, z=1.0), cb.AccelVec(x=0.0001, y=-0.0001, z=0.0)],
            cmds=[
                cmd.BootloaderCommand(request_id=3, failed=True, cmd=cmd.Command.HALT, param=9),
                cmd.BootloaderCommand(request_id=4, failed=False, cmd=cmd.Command.NOP, param=0),
            ],
            nz=cmd.NonZeroMessage(required_pkt=cmd.Packet.make_Ping(), tag_id=77),
        ).encode()

        # BISTRO v1 feature vectors: int<>, qnormW<>, fixed<>, flags, string, sparse/clamped, reserved, align
        v_rf = cmd.RangeFixedStruct(
            offset_u=17, offset_s=-3, neg_only=-42, temp_c=23.5, level=15.5, ratio=0.5, sym=0.0
        ).encode()
        v_tc = cmd.TextAndClamped(
            sensor_flags=cmd.SensorFlags.ACTIVE | cmd.SensorFlags.ERROR,
            tag_fixed="ABCD",
            label="café",
            short_str="abcd",
            c_u4=99,
            c_s4=-99,
            c_range=3,
            c_qnorm=2.0,
            c_fixed=15.0,
            short_arr=[1, 2, 3],
            short_bytes=b"\xAA\xBB\xCC",
            sparse_u32=0x123456,
            sparse_arr=[1, 2],
            sparse_struct=cb.AccelVec(x=-0.5, y=0.0, z=0.5),
        ).encode()
        v_tc_sparse_zero = cmd.TextAndClamped(
            tag_fixed="\0\0\0\0",
            c_range=10,
            c_fixed=0.0,
        ).encode()
        v_as = cmd.AlignStruct(head=5, aligned_byte=0xC3).encode()
        assert list(v_as) == [0x05, 0xC3]
        v_am0 = cmd.AlignMessage(b=True, a=0, aligned_val=0x1234, tail=17).encode()
        assert (v_am0[0] & 1) == 0, "AlignMessage tiebreak must select Mode 0"
        v_am1 = cmd.AlignMessage(b=True, a=0, aligned_val=0, tail=0).encode()
        assert (v_am1[0] & 1) == 1, "AlignMessage sparse must select Mode 1"
        v_ss = cmd.SparseStruct(rssi_hist=[0, 0, 0, 0, 0, 5, 8, 11]).encode()
        assert len(v_ss) == 5
        v_sm = cmd.SparseShowcase(
            rssi_hist=[0, 0, 0, 0, 0, 5, 8, 11],
            fixed_sparse=[0, 5, 0, 0],
            opt_sparse=[0, 7],
            sparse_bytes_arr=[0, 0x42, 0],
            scalar_sparse=300,
        ).encode()
        v_sm_opt_none = cmd.SparseShowcase(
            rssi_hist=[0, 0, 0, 0, 0, 5, 8, 11],
        ).encode()
        assert len(v_sm_opt_none) == 5  # 39 bits in Mode 1

        # Verify float16 reference table for edge cases + full 16-bit bit patterns.
        f16_ref = []
        for h in range(65536):
            f = struct.unpack("<e", h.to_bytes(2, "little"))[0]
            if math.isnan(f):
                f16_ref.append(0x7FC00000)
            else:
                f16_ref.append(int.from_bytes(struct.pack("<f", f), "little"))

        cpp_src = f'''\
#include <array>
#include <bit>
#include <cstdio>
#include <limits>
#include <span>
#include <stdint.h>

#include "commands.bistro.hpp"

using namespace bist::commands;
using namespace bist::common;

template <typename T, size_t N>
bool verify_vector( const char* name, const T& msg, const std::array<uint8_t, N>& expected )
{{
	std::array<uint8_t, bistro::traits<T>::max_bytes + 4> buf{{}};
	const auto written = bistro::encode( msg, buf );
	if ( !written )
	{{
		std::fprintf( stderr, "%s: encode failed (%u)\\n", name, static_cast<unsigned>( written.error() ) );
		return false;
	}}
	if ( *written != N )
	{{
		std::fprintf( stderr, "%s: size mismatch: C++=%zu Python=%zu\\n", name, *written, N );
		return false;
	}}
	for ( size_t i = 0; i < N; ++i )
	{{
		if ( buf[i] != expected[i] )
		{{
			std::fprintf( stderr, "%s: byte[%zu] mismatch: C++=0x%02X Python=0x%02X\\n",
			              name, i, buf[i], expected[i] );
			return false;
		}}
	}}

	T decoded{{}};
	const auto read = bistro::decode( expected, decoded );
	if ( !read || *read != N )
	{{
		std::fprintf( stderr, "%s: decode failed\\n", name );
		return false;
	}}

	std::array<uint8_t, bistro::traits<T>::max_bytes + 4> re_buf{{}};
	const auto re_written = bistro::encode( decoded, re_buf );
	if ( !re_written || *re_written != N )
	{{
		std::fprintf( stderr, "%s: re-encode size mismatch\\n", name );
		return false;
	}}
	for ( size_t i = 0; i < N; ++i )
	{{
		if ( re_buf[i] != expected[i] )
		{{
			std::fprintf( stderr, "%s: re-encode byte[%zu] mismatch\\n", name, i );
			return false;
		}}
	}}
	return true;
}}

static const uint32_t kF16Ref[65536] = {{
	{", ".join(f"0x{x:08X}u" for x in f16_ref)}
}};

int main()
{{
	static_assert( bist::commands::kSchemaHash == 0x{cmd.SCHEMA_HASH:08X}u );
	static_assert( bistro::traits<BootloaderCommand>::schema_hash == 0x{cmd.BootloaderCommand.SCHEMA_HASH:08X}u );
	static_assert( bistro::traits<DeviceStatus>::schema_hash == 0x{cmd.DeviceStatus.SCHEMA_HASH:08X}u );
	static_assert( bistro::traits<Packet>::schema_hash == 0x{cmd.Packet.SCHEMA_HASH:08X}u );
	static_assert( bistro::traits<CompoundArrays>::schema_hash == 0x{cmd.CompoundArrays.SCHEMA_HASH:08X}u );

	bool ok = true;

	ok &= verify_vector( "boot_full",
		BootloaderCommand{{ .request_id = 5, .failed = true, .cmd = Command::WRITE, .param = 0xA5u }},
		std::array<uint8_t, {len(v_boot_full)}>{{ {hex_array(v_boot_full)} }} );

	ok &= verify_vector( "boot_sparse",
		BootloaderCommand{{ .request_id = 5, .failed = false, .cmd = Command::VERSION, .param = 0 }},
		std::array<uint8_t, {len(v_boot_sparse)}>{{ {hex_array(v_boot_sparse)} }} );

	ok &= verify_vector( "boot_zero",
		BootloaderCommand{{}},
		std::array<uint8_t, {len(v_boot_zero)}>{{ {hex_array(v_boot_zero)} }} );

	ok &= verify_vector( "device_typical",
		DeviceStatus{{
			.event_counter = 42, .accel = std::nullopt, .battery = 0.5f, .load_pct = 17,
			.status_flags = 1, .last_event_delta = 12, .values = {{}},
		}},
		std::array<uint8_t, {len(v_device_typical)}>{{ {hex_array(v_device_typical)} }} );

	ok &= verify_vector( "device_near_zero",
		DeviceStatus{{
			.accel = AccelVec{{ 0.0f, 0.0f, 0.0f }}, .battery = 0.01f,
		}},
		std::array<uint8_t, {len(v_device_near_zero)}>{{ {hex_array(v_device_near_zero)} }} );

	ok &= verify_vector( "device_full",
		DeviceStatus{{
			.event_counter = 255, .accel = AccelVec{{ -1.0f, 0.0f, 1.0f }}, .battery = 1.0f, .load_pct = 200,
			.status_flags = 0xCAFEu, .last_event_delta = 65535,
			.values = {{ {{ 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 }} }},
		}},
		std::array<uint8_t, {len(v_device_full)}>{{ {hex_array(v_device_full)} }} );

	ok &= verify_vector( "device_opt_a",
		DeviceStatus{{
			.event_counter = 1, .accel = std::nullopt, .battery = 0.0f, .load_pct = 0,
			.status_flags = 0, .last_event_delta = 0,
			.values = {{ {{ 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0 }} }},
		}},
		std::array<uint8_t, {len(v_device_opt_a)}>{{ {hex_array(v_device_opt_a)} }} );

	ok &= verify_vector( "pkt_ping",
		Packet::make_Ping(),
		std::array<uint8_t, {len(v_pkt_ping)}>{{ {hex_array(v_pkt_ping)} }} );

	ok &= verify_vector( "pkt_boot",
		Packet::make_boot( BootloaderCommand{{ .request_id = 63, .failed = true, .cmd = Command::ERASE, .param = 0x11u }} ),
		std::array<uint8_t, {len(v_pkt_boot)}>{{ {hex_array(v_pkt_boot)} }} );

	KitchenSink sink{{}};
	sink.s16 = -129;
	sink.s32 = -100000;
	sink.u32 = 0x123456u;
	sink.u64 = 0x0102030405060708ULL;
	sink.s64 = -9876543210123LL;
	sink.f16 = bistro::float16::from_float( -3.5f );
	sink.f32 = 1.25f;
	sink.f64 = -42.5;
	sink.u5 = 0.5f;
	sink.s5 = -0.5f;
	sink.u24 = 5.0f;
	sink.s24 = -2.5f;
	sink.raw = {{ {{ 0xDEu, 0xADu, 0xBEu, 0xEFu }} }};
	sink.mac = {{ 0x11u, 0x22u, 0x33u, 0x44u }};
	sink.fixed_arr = {{ 1, 2, 3, 7 }};
	sink.opt_arr = bistro::repeated<uint8_t, 4>{{}};
	sink.opt_pkt = Packet::make_Ping();
	sink.i8 = -128;
	sink.u1 = 1;
	sink.u64_fixed = 0xFEEDFACECAFEBEEFULL;
	sink.s64_fixed = std::numeric_limits<int64_t>::min();
	sink.single_bounded = {{ {{ 9 }} }};
	sink.dup = DuplicateTypes::make_channel( 12 );

	ok &= verify_vector( "kitchen_sink",
		sink,
		std::array<uint8_t, {len(v_sink)}>{{ {hex_array(v_sink)} }} );

	ok &= verify_vector( "kitchen_sink_empty",
		KitchenSink{{}},
		std::array<uint8_t, {len(v_sink_empty)}>{{ {hex_array(v_sink_empty)} }} );

	NonZeroMessage nz0{{}};
	nz0.required_pkt = Packet::make_Ping();
	nz0.tag_id = 0;
	ok &= verify_vector( "nz_zero",
		nz0,
		std::array<uint8_t, {len(v_nz_zero)}>{{ {hex_array(v_nz_zero)} }} );

	NonZeroMessage nz1{{}};
	nz1.required_pkt = Packet::make_Ping();
	nz1.tag_id = 77;
	ok &= verify_vector( "nz_full",
		nz1,
		std::array<uint8_t, {len(v_nz_full)}>{{ {hex_array(v_nz_full)} }} );

	ok &= verify_vector( "unmasked_empty",
		UnmaskedMessage{{}},
		std::array<uint8_t, {len(v_unmasked_empty)}>{{ {hex_array(v_unmasked_empty)} }} );

	UnmaskedMessage um1{{}};
	um1.one_b = OneBitStruct{{ .flag = true }};
	um1.opt_u32 = 500u;
	um1.opt_like = {{ {{ 7 }} }};
	um1.flag = true;
	ok &= verify_vector( "unmasked_full",
		um1,
		std::array<uint8_t, {len(v_unmasked_full)}>{{ {hex_array(v_unmasked_full)} }} );

	CompoundArrays ca{{}};
	ca.fixed_vecs[0] = AccelVec{{ -1.0f, 0.0f, 1.0f }};
	ca.fixed_vecs[1] = AccelVec{{ 0.0001f, -0.0001f, 0.0f }};
	(void)ca.cmds.push_back( BootloaderCommand{{ 3, true, Command::HALT, 9 }} );
	(void)ca.cmds.push_back( BootloaderCommand{{ 4, false, Command::NOP, 0 }} );
	ca.nz.required_pkt = Packet::make_Ping();
	ca.nz.tag_id = 77;

	ok &= verify_vector( "compound_arrays",
		ca,
		std::array<uint8_t, {len(v_compound)}>{{ {hex_array(v_compound)} }} );

	RangeFixedStruct rf{{}};
	rf.offset_u = 17;
	rf.offset_s = -3;
	rf.neg_only = -42;
	rf.temp_c = 23.5f;
	rf.level = 15.5f;
	rf.ratio = 0.5f;
	rf.sym = 0.0f;
	ok &= verify_vector( "range_fixed",
		rf,
		std::array<uint8_t, {len(v_rf)}>{{ {hex_array(v_rf)} }} );

	TextAndClamped tc{{}};
	tc.sensor_flags = SensorFlags::ACTIVE | SensorFlags::ERROR;
	tc.tag_fixed = {{ 'A', 'B', 'C', 'D' }};
	(void)tc.label.assign( "caf\\xC3\\xA9" );
	tc.short_str.assign_truncated( "abcd\\xE2\\x82\\xAC" );
	tc.c_u4 = 99u;
	tc.c_s4 = -99;
	tc.c_range = 3;
	tc.c_qnorm = 2.0f;
	tc.c_fixed = 15.0f;
	tc.short_arr.assign_truncated( std::array<uint8_t, 5>{{ 1, 2, 3, 4, 5 }} );
	tc.short_bytes.assign_truncated( std::array<uint8_t, 4>{{ 0xAAu, 0xBBu, 0xCCu, 0xDDu }} );
	tc.sparse_u32 = 0x123456u;
	tc.sparse_arr = {{ {{ 1, 2 }} }};
	tc.sparse_struct = AccelVec{{ -0.5f, 0.0f, 0.5f }};
	ok &= verify_vector( "text_clamped",
		tc,
		std::array<uint8_t, {len(v_tc)}>{{ {hex_array(v_tc)} }} );

	TextAndClamped tc0{{}};
	tc0.c_range = 10;
	ok &= verify_vector( "text_clamped_sparse_zero",
		tc0,
		std::array<uint8_t, {len(v_tc_sparse_zero)}>{{ {hex_array(v_tc_sparse_zero)} }} );

	AlignStruct as{{}};
	as.head = 5;
	as.aligned_byte = 0xC3u;
	ok &= verify_vector( "align_struct",
		as,
		std::array<uint8_t, {len(v_as)}>{{ {hex_array(v_as)} }} );

	AlignMessage am0{{}};
	am0.b = true;
	am0.a = 0;
	am0.aligned_val = 0x1234u;
	am0.tail = 17;
	ok &= verify_vector( "align_msg_m0",
		am0,
		std::array<uint8_t, {len(v_am0)}>{{ {hex_array(v_am0)} }} );

	AlignMessage am1{{}};
	am1.b = true;
	ok &= verify_vector( "align_msg_m1",
		am1,
		std::array<uint8_t, {len(v_am1)}>{{ {hex_array(v_am1)} }} );

	SparseStruct ss{{}};
	ss.rssi_hist = {{ {{ 0, 0, 0, 0, 0, 5, 8, 11 }} }};
	ok &= verify_vector( "sparse_struct",
		ss,
		std::array<uint8_t, {len(v_ss)}>{{ {hex_array(v_ss)} }} );

	SparseShowcase sm{{}};
	sm.rssi_hist = {{ {{ 0, 0, 0, 0, 0, 5, 8, 11 }} }};
	sm.fixed_sparse = {{ 0, 5, 0, 0 }};
	sm.opt_sparse = bistro::repeated<uint8_t, 4>{{ {{ 0, 7 }} }};
	sm.sparse_bytes_arr = {{ {{ 0, 0x42u, 0 }} }};
	sm.scalar_sparse = 300;
	ok &= verify_vector( "sparse_showcase",
		sm,
		std::array<uint8_t, {len(v_sm)}>{{ {hex_array(v_sm)} }} );

	SparseShowcase sm_none{{}};
	sm_none.rssi_hist = {{ {{ 0, 0, 0, 0, 0, 5, 8, 11 }} }};
	ok &= verify_vector( "sparse_showcase_opt_none",
		sm_none,
		std::array<uint8_t, {len(v_sm_opt_none)}>{{ {hex_array(v_sm_opt_none)} }} );

	// Exhaustive 65,536 float16 verification against Python struct("<e")
	for ( uint32_t i = 0; i < 65536u; ++i )
	{{
		const auto h = static_cast<uint16_t>( i );
		const float f = bistro::float16::from_bits( h ).to_float();
		const uint32_t got = std::bit_cast<uint32_t>( f );
		const uint32_t exp = kF16Ref[i];
		const bool exp_nan = ( exp == 0x7FC00000u );
		if ( exp_nan )
		{{
			if ( f == f )
			{{
				std::fprintf( stderr, "float16[0x%04X]: expected NaN\\n", h );
				ok = false;
				break;
			}}
		}}
		else
		{{
			if ( got != exp )
			{{
				std::fprintf( stderr, "float16[0x%04X]: to_float mismatch got=0x%08X exp=0x%08X\\n", h, got, exp );
				ok = false;
				break;
			}}
			const uint16_t rt = bistro::float16::from_float( f ).to_bits();
			if ( rt != h )
			{{
				std::fprintf( stderr, "float16[0x%04X]: round-trip mismatch got=0x%04X\\n", h, rt );
				ok = false;
				break;
			}}
		}}
	}}

	if ( !ok )
		return 1;
	std::printf( "wire_compat: all vectors + 65536 float16 values bit-identical\\n" );
	return 0;
}}
'''
        harness = tmp / "wire_compat.cpp"
        exe = tmp / "wire_compat"
        harness.write_text(cpp_src, encoding="utf-8")

        subprocess.run(
            [
                args.cxx,
                "-std=c++23",
                "-fno-exceptions",
                "-fno-rtti",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-O2",
                f"-I{repo / 'src'}",
                f"-I{out_cpp}",
                str(harness),
                "-o",
                str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True)

        if args.dotnet:
            tfm = _detect_dotnet_tfm(args.dotnet)
            cs_proj_dir = tmp / "cs_compat"
            cs_proj_dir.mkdir(parents=True, exist_ok=True)
            for g in out_cs.glob("*.cs"):
                shutil.copy2(g, cs_proj_dir / g.name)

            (cs_proj_dir / "CsCompat.csproj").write_text(f'''\
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <BistroTargetFramework>{tfm}</BistroTargetFramework>
    <TargetFramework>$(BistroTargetFramework)</TargetFramework>
    <LangVersion>12</LangVersion>
    <Nullable>enable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="{repo / 'src' / 'Bistro.NET' / 'Bistro.NET.csproj'}" />
  </ItemGroup>
</Project>
''', encoding="utf-8")

            (cs_proj_dir / "Program.cs").write_text(f'''\
using System;
using Bist.Commands;
using Bist.Common;
using Bistro;

internal static class Program
{{
    private static bool Verify<T>(string name, in T msg, ReadOnlySpan<byte> expected)
        where T : struct, IBistroCodec<T>, IEquatable<T>
    {{
        Span<byte> buf = stackalloc byte[256];
        var err = msg.Encode(buf, out int written);
        if (err != BistroError.Ok)
        {{
            Console.Error.WriteLine($"{{name}}: C# encode failed ({{err}})");
            return false;
        }}
        if (written != expected.Length || !buf[..written].SequenceEqual(expected))
        {{
            Console.Error.WriteLine($"{{name}}: C# bytes mismatch (len={{written}}, exp={{expected.Length}})");
            return false;
        }}
        err = T.Decode(expected, out T decoded, out int read);
        if (err != BistroError.Ok || read != expected.Length)
        {{
            Console.Error.WriteLine($"{{name}}: C# decode failed ({{err}}, read={{read}})");
            return false;
        }}
        Span<byte> reBuf = stackalloc byte[256];
        err = decoded.Encode(reBuf, out int reWritten);
        if (err != BistroError.Ok || reWritten != expected.Length || !reBuf[..reWritten].SequenceEqual(expected))
        {{
            Console.Error.WriteLine($"{{name}}: C# re-encode mismatch");
            return false;
        }}
        return true;
    }}

    public static int Main()
    {{
        uint hUnit = Bist.Commands.BistroSchema.SchemaHash;
        uint hBoot = BootloaderCommand.SchemaHash;
        uint hDev = DeviceStatus.SchemaHash;
        uint hPkt = Packet.SchemaHash;
        uint hComp = CompoundArrays.SchemaHash;
        if (hUnit != 0x{cmd.SCHEMA_HASH:08X}u ||
            hBoot != 0x{cmd.BootloaderCommand.SCHEMA_HASH:08X}u ||
            hDev != 0x{cmd.DeviceStatus.SCHEMA_HASH:08X}u ||
            hPkt != 0x{cmd.Packet.SCHEMA_HASH:08X}u ||
            hComp != 0x{cmd.CompoundArrays.SCHEMA_HASH:08X}u)
        {{
            Console.Error.WriteLine("SchemaHash mismatch");
            return 1;
        }}

        bool ok = true;

        ok &= Verify("boot_full",
            new BootloaderCommand {{ RequestId = 5, Failed = true, Cmd = Command.Write, Param = 0xA5 }},
            new byte[] {{ {hex_array_cs(v_boot_full)} }});

        ok &= Verify("boot_sparse",
            new BootloaderCommand {{ RequestId = 5, Failed = false, Cmd = Command.Version, Param = 0 }},
            new byte[] {{ {hex_array_cs(v_boot_sparse)} }});

        ok &= Verify("boot_zero",
            default(BootloaderCommand),
            new byte[] {{ {hex_array_cs(v_boot_zero)} }});

        ok &= Verify("device_typical",
            new DeviceStatus {{ EventCounter = 42, Accel = null, Battery = 0.5f, LoadPct = 17, StatusFlags = 1, LastEventDelta = 12 }},
            new byte[] {{ {hex_array_cs(v_device_typical)} }});

        ok &= Verify("device_near_zero",
            new DeviceStatus {{ Accel = new AccelVec {{ X = 0.0f, Y = 0.0f, Z = 0.0f }}, Battery = 0.01f }},
            new byte[] {{ {hex_array_cs(v_device_near_zero)} }});

        var df = new DeviceStatus
        {{
            EventCounter = 255,
            Accel = new AccelVec {{ X = -1.0f, Y = 0.0f, Z = 1.0f }},
            Battery = 1.0f,
            LoadPct = 200,
            StatusFlags = 0xCAFE,
            LastEventDelta = 65535,
        }};
        df.Values.TrySet(new byte[] {{ 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 }});
        ok &= Verify("device_full", df, new byte[] {{ {hex_array_cs(v_device_full)} }});

        var doa = new DeviceStatus {{ EventCounter = 1 }};
        doa.Values.TrySet(new byte[] {{ 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0 }});
        ok &= Verify("device_opt_a", doa, new byte[] {{ {hex_array_cs(v_device_opt_a)} }});

        ok &= Verify("pkt_ping", Packet.FromPing(), new byte[] {{ {hex_array_cs(v_pkt_ping)} }});
        ok &= Verify("pkt_boot",
            Packet.FromBoot(new BootloaderCommand {{ RequestId = 63, Failed = true, Cmd = Command.Erase, Param = 0x11 }}),
            new byte[] {{ {hex_array_cs(v_pkt_boot)} }});

        var sink = new KitchenSink
        {{
            S16 = -129, S32 = -100000, U32 = 0x123456u, U64 = 0x0102030405060708UL, S64 = -9876543210123L,
            F16 = (Half)(-3.5f), F32 = 1.25f, F64 = -42.5,
            U5 = 0.5f, S5 = -0.5f, U24 = 5.0f, S24 = -2.5f,
            OptArr = default(BistroRepeated<byte, KitchenSink.OptArrBuf>),
            OptPkt = Packet.FromPing(),
            I8 = -128, U1 = 1, U64Fixed = 0xFEEDFACECAFEBEEFUL, S64Fixed = long.MinValue,
            Dup = DuplicateTypes.FromChannel(12),
        }};
        sink.Raw.TrySet(new byte[] {{ 0xDE, 0xAD, 0xBE, 0xEF }});
        (stackalloc byte[] {{ 0x11, 0x22, 0x33, 0x44 }}).CopyTo(sink.Mac.AsSpan());
        sink.FixedArr[0] = 1; sink.FixedArr[1] = 2; sink.FixedArr[2] = 3; sink.FixedArr[3] = 7;
        sink.SingleBounded.TryAdd(9);
        ok &= Verify("kitchen_sink", sink, new byte[] {{ {hex_array_cs(v_sink)} }});
        ok &= Verify("kitchen_sink_empty", default(KitchenSink), new byte[] {{ {hex_array_cs(v_sink_empty)} }});

        ok &= Verify("nz_zero",
            new NonZeroMessage {{ RequiredPkt = Packet.FromPing(), TagId = 0 }},
            new byte[] {{ {hex_array_cs(v_nz_zero)} }});
        ok &= Verify("nz_full",
            new NonZeroMessage {{ RequiredPkt = Packet.FromPing(), TagId = 77 }},
            new byte[] {{ {hex_array_cs(v_nz_full)} }});

        ok &= Verify("unmasked_empty",
            default(UnmaskedMessage),
            new byte[] {{ {hex_array_cs(v_unmasked_empty)} }});
        var um1 = new UnmaskedMessage
        {{
            OneB = new OneBitStruct {{ Flag = true }},
            OptU32 = 500u,
            Flag = true,
        }};
        um1.OptLike.TryAdd(7);
        ok &= Verify("unmasked_full", um1, new byte[] {{ {hex_array_cs(v_unmasked_full)} }});

        var ca = new CompoundArrays
        {{
            Nz = new NonZeroMessage {{ RequiredPkt = Packet.FromPing(), TagId = 77 }},
        }};
        ca.FixedVecs[0] = new AccelVec {{ X = -1.0f, Y = 0.0f, Z = 1.0f }};
        ca.FixedVecs[1] = new AccelVec {{ X = 0.0001f, Y = -0.0001f, Z = 0.0f }};
        ca.Cmds.TryAdd(new BootloaderCommand {{ RequestId = 3, Failed = true, Cmd = Command.Halt, Param = 9 }});
        ca.Cmds.TryAdd(new BootloaderCommand {{ RequestId = 4, Failed = false, Cmd = Command.Nop, Param = 0 }});
        ok &= Verify("compound_arrays", ca, new byte[] {{ {hex_array_cs(v_compound)} }});

        ok &= Verify("range_fixed",
            new RangeFixedStruct {{ OffsetU = 17, OffsetS = -3, NegOnly = -42, TempC = 23.5f, Level = 15.5f, Ratio = 0.5f, Sym = 0.0f }},
            new byte[] {{ {hex_array_cs(v_rf)} }});

        var tc = new TextAndClamped
        {{
            SensorFlags = SensorFlags.Active | SensorFlags.Error,
            CU4 = 99,
            CS4 = -99,
            CRange = 3,
            CQnorm = 2.0f,
            CFixed = 15.0f,
            SparseU32 = 0x123456u,
            SparseStruct = new AccelVec {{ X = -0.5f, Y = 0.0f, Z = 0.5f }},
        }};
        "ABCD"u8.CopyTo(tc.TagFixed.AsSpan());
        tc.Label.TrySet("café");
        tc.ShortStr.TrySetTruncated("abcd€");
        tc.ShortArr.SetTruncated(new byte[] {{ 1, 2, 3, 4, 5 }});
        tc.ShortBytes.SetTruncated(new byte[] {{ 0xAA, 0xBB, 0xCC, 0xDD }});
        tc.SparseArr.TryAdd(1);
        tc.SparseArr.TryAdd(2);
        ok &= Verify("text_clamped", tc, new byte[] {{ {hex_array_cs(v_tc)} }});

        var tc0 = new TextAndClamped {{ CRange = 10 }};
        ok &= Verify("text_clamped_sparse_zero", tc0, new byte[] {{ {hex_array_cs(v_tc_sparse_zero)} }});

        ok &= Verify("align_struct",
            new AlignStruct {{ Head = 5, AlignedByte = 0xC3 }},
            new byte[] {{ {hex_array_cs(v_as)} }});

        ok &= Verify("align_msg_m0",
            new AlignMessage {{ B = true, A = 0, AlignedVal = 0x1234, Tail = 17 }},
            new byte[] {{ {hex_array_cs(v_am0)} }});

        ok &= Verify("align_msg_m1",
            new AlignMessage {{ B = true }},
            new byte[] {{ {hex_array_cs(v_am1)} }});

        var ss = new SparseStruct();
        ss.RssiHist.TrySet(new byte[] {{ 0, 0, 0, 0, 0, 5, 8, 11 }});
        ok &= Verify("sparse_struct", ss, new byte[] {{ {hex_array_cs(v_ss)} }});

        var sm = new SparseShowcase {{ ScalarSparse = 300 }};
        sm.RssiHist.TrySet(new byte[] {{ 0, 0, 0, 0, 0, 5, 8, 11 }});
        sm.FixedSparse[1] = 5;
        var optS = default(BistroRepeated<byte, SparseShowcase.OptSparseBuf>);
        optS.TrySet(new byte[] {{ 0, 7 }});
        sm.OptSparse = optS;
        sm.SparseBytesArr.TrySet(new byte[] {{ 0, 0x42, 0 }});
        ok &= Verify("sparse_showcase", sm, new byte[] {{ {hex_array_cs(v_sm)} }});

        var smNone = new SparseShowcase();
        smNone.RssiHist.TrySet(new byte[] {{ 0, 0, 0, 0, 0, 5, 8, 11 }});
        ok &= Verify("sparse_showcase_opt_none", smNone, new byte[] {{ {hex_array_cs(v_sm_opt_none)} }});

        if (!ok) return 1;
        Console.WriteLine("wire_compat (C#): all vectors bit-identical");
        return 0;
    }}
}}
''', encoding="utf-8")

            offline_targets = tmp / "offline.targets"
            offline_targets.write_text('''\
<Project>
  <Target Name="_RemoveUnusedAspNetCore" BeforeTargets="ProcessFrameworkReferences">
    <ItemGroup>
      <KnownFrameworkReference Remove="Microsoft.AspNetCore.App" />
    </ItemGroup>
  </Target>
</Project>
''', encoding="utf-8")

            import os
            env = os.environ.copy()
            env["XDG_RUNTIME_DIR"] = str(tmp)
            env["DOTNET_CLI_HOME"] = str(tmp)
            env["DOTNET_NOLOGO"] = "1"
            env["DOTNET_SKIP_FIRST_TIME_EXPERIENCE"] = "1"
            env["MSBuildEnableWorkloadResolver"] = "false"

            build_cmd = [
                args.dotnet, "build", str(cs_proj_dir / "CsCompat.csproj"),
                "-c", "Release",
                f"-p:BistroTargetFramework={tfm}",
                "-p:UseAppHost=false",
                "-p:NuGetAudit=false",
                f"-p:CustomAfterMicrosoftCommonTargets={offline_targets}",
            ]
            packs_dir = Path("/usr/share/dotnet/packs")
            if packs_dir.is_dir():
                build_cmd.append(f"-p:RestoreSources={packs_dir}")
            subprocess.run(build_cmd, check=True, env=env)
            subprocess.run(
                [args.dotnet, str(cs_proj_dir / "bin" / "Release" / tfm / "CsCompat.dll")],
                check=True,
                env=env,
            )

        if args.node:
            (out_js / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            js_compat = out_js / "js_compat.mjs"
            js_compat.write_text(f'''\
import assert from "node:assert/strict";
import {{
  SCHEMA_HASH, MAX_VALUES, Command, SensorFlags, BootloaderCommand, DeviceStatus,
  Packet, DuplicateTypes, KitchenSink, NonZeroMessage, UnmaskedMessage,
  CompoundArrays, RangeFixedStruct, TextAndClamped, AlignStruct, AlignMessage,
  SparseStruct, SparseShowcase,
  BistroCodecError, BistroErrorCode,
}} from "./commands.bistro.js";
import {{ MAC_LEN, AccelVec, OneBitStruct }} from "./common.bistro.js";
import {{ _floatToF16Bits, _f16BitsToFloat }} from "./bistro_runtime.js";

assert.equal(SCHEMA_HASH, 0x{cmd.SCHEMA_HASH:08X});
assert.equal(BootloaderCommand.SCHEMA_HASH, 0x{cmd.BootloaderCommand.SCHEMA_HASH:08X});
assert.equal(DeviceStatus.SCHEMA_HASH, 0x{cmd.DeviceStatus.SCHEMA_HASH:08X});
assert.equal(Packet.SCHEMA_HASH, 0x{cmd.Packet.SCHEMA_HASH:08X});
assert.equal(CompoundArrays.SCHEMA_HASH, 0x{cmd.CompoundArrays.SCHEMA_HASH:08X});
assert.equal(MAX_VALUES, 16);
assert.equal(MAC_LEN, 4);

function verify(name, Cls, msg, expected) {{
  const wire = msg.encode();
  assert.deepEqual([...wire], expected, `${{name}}: encode mismatch`);

  const intoBuf = new Uint8Array(Cls.MAX_BYTES + 4);
  const written = msg.encodeInto(intoBuf);
  assert.equal(written, expected.length, `${{name}}: encodeInto length mismatch`);
  assert.deepEqual([...intoBuf.subarray(0, written)], expected, `${{name}}: encodeInto bytes mismatch`);

  if (expected.length > 0) {{
    assert.throws(
      () => msg.encodeInto(new Uint8Array(expected.length - 1)),
      (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.BUFFER_TOO_SMALL,
      `${{name}}: expected BUFFER_TOO_SMALL`,
    );
  }}

  const {{ value: decoded, bytesRead }} = Cls.decode(new Uint8Array(expected));
  assert.equal(bytesRead, expected.length, `${{name}}: bytesRead mismatch`);
  const reWire = decoded.encode();
  assert.deepEqual([...reWire], expected, `${{name}}: re-encode mismatch`);
}}

verify("boot_full", BootloaderCommand,
  new BootloaderCommand({{ request_id: 5, failed: true, cmd: Command.WRITE, param: 0xA5 }}),
  [{hex_array_js(v_boot_full)}]);

verify("boot_sparse", BootloaderCommand,
  new BootloaderCommand({{ request_id: 5, failed: false, cmd: Command.VERSION, param: 0 }}),
  [{hex_array_js(v_boot_sparse)}]);

verify("boot_zero", BootloaderCommand,
  new BootloaderCommand(),
  [{hex_array_js(v_boot_zero)}]);

verify("device_typical", DeviceStatus,
  new DeviceStatus({{ event_counter: 42, accel: null, battery: 0.5, load_pct: 17, status_flags: 1, last_event_delta: 12, values: [] }}),
  [{hex_array_js(v_device_typical)}]);

verify("device_near_zero", DeviceStatus,
  new DeviceStatus({{ accel: new AccelVec({{ x: 0.0, y: 0.0, z: 0.0 }}), battery: 0.01 }}),
  [{hex_array_js(v_device_near_zero)}]);
assert.equal(new DeviceStatus({{ battery: 0.01 }}).encode().length, 1);

verify("device_full", DeviceStatus,
  new DeviceStatus({{
    event_counter: 255,
    accel: new AccelVec({{ x: -1.0, y: 0.0, z: 1.0 }}),
    battery: 1.0,
    load_pct: 200,
    status_flags: 0xCAFE,
    last_event_delta: 65535,
    values: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
  }}),
  [{hex_array_js(v_device_full)}]);

verify("device_opt_a", DeviceStatus,
  new DeviceStatus({{
    event_counter: 1,
    values: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0],
  }}),
  [{hex_array_js(v_device_opt_a)}]);

verify("pkt_ping", Packet, Packet.make_Ping(), [{hex_array_js(v_pkt_ping)}]);
verify("pkt_boot", Packet,
  Packet.make_boot(new BootloaderCommand({{ request_id: 63, failed: true, cmd: Command.ERASE, param: 0x11 }})),
  [{hex_array_js(v_pkt_boot)}]);

verify("kitchen_sink", KitchenSink,
  new KitchenSink({{
    s16: -129,
    s32: -100000,
    u32: 0x123456,
    u64: 0x0102030405060708n,
    s64: -9876543210123n,
    f16: -3.5,
    f32: 1.25,
    f64: -42.5,
    u5: 0.5,
    s5: -0.5,
    u24: 5.0,
    s24: -2.5,
    raw: new Uint8Array([0xDE, 0xAD, 0xBE, 0xEF]),
    mac: new Uint8Array([0x11, 0x22, 0x33, 0x44]),
    fixed_arr: [1, 2, 3, 7],
    opt_arr: [],
    opt_pkt: Packet.make_Ping(),
    i8: -128,
    u1: 1,
    u64_fixed: 0xFEEDFACECAFEBEEFn,
    s64_fixed: -(1n << 63n),
    single_bounded: [9],
    dup: DuplicateTypes.make_channel(12),
  }}),
  [{hex_array_js(v_sink)}]);

verify("kitchen_sink_empty", KitchenSink, new KitchenSink(), [{hex_array_js(v_sink_empty)}]);

verify("nz_zero", NonZeroMessage,
  new NonZeroMessage({{ required_pkt: Packet.make_Ping(), tag_id: 0 }}),
  [{hex_array_js(v_nz_zero)}]);

verify("nz_full", NonZeroMessage,
  new NonZeroMessage({{ required_pkt: Packet.make_Ping(), tag_id: 77 }}),
  [{hex_array_js(v_nz_full)}]);

verify("unmasked_empty", UnmaskedMessage, new UnmaskedMessage(), [{hex_array_js(v_unmasked_empty)}]);
verify("unmasked_full", UnmaskedMessage,
  new UnmaskedMessage({{
    one_b: new OneBitStruct({{ flag: true }}),
    opt_u32: 500,
    opt_like: [7],
    flag: true,
  }}),
  [{hex_array_js(v_unmasked_full)}]);

verify("compound_arrays", CompoundArrays,
  new CompoundArrays({{
    fixed_vecs: [
      new AccelVec({{ x: -1.0, y: 0.0, z: 1.0 }}),
      new AccelVec({{ x: 0.0001, y: -0.0001, z: 0.0 }}),
    ],
    cmds: [
      new BootloaderCommand({{ request_id: 3, failed: true, cmd: Command.HALT, param: 9 }}),
      new BootloaderCommand({{ request_id: 4, failed: false, cmd: Command.NOP, param: 0 }}),
    ],
    nz: new NonZeroMessage({{ required_pkt: Packet.make_Ping(), tag_id: 77 }}),
  }}),
  [{hex_array_js(v_compound)}]);

verify("range_fixed", RangeFixedStruct,
  new RangeFixedStruct({{
    offset_u: 17, offset_s: -3, neg_only: -42, temp_c: 23.5, level: 15.5, ratio: 0.5, sym: 0.0,
  }}),
  [{hex_array_js(v_rf)}]);

verify("text_clamped", TextAndClamped,
  new TextAndClamped({{
    sensor_flags: SensorFlags.ACTIVE | SensorFlags.ERROR,
    tag_fixed: "ABCD",
    label: "café",
    short_str: "abcd",
    c_u4: 99,
    c_s4: -99,
    c_range: 3,
    c_qnorm: 2.0,
    c_fixed: 15.0,
    short_arr: [1, 2, 3],
    short_bytes: new Uint8Array([0xAA, 0xBB, 0xCC]),
    sparse_u32: 0x123456,
    sparse_arr: [1, 2],
    sparse_struct: new AccelVec({{ x: -0.5, y: 0.0, z: 0.5 }}),
  }}),
  [{hex_array_js(v_tc)}]);

verify("text_clamped_sparse_zero", TextAndClamped,
  new TextAndClamped({{ tag_fixed: "\\0\\0\\0\\0", c_range: 10, c_fixed: 0.0 }}),
  [{hex_array_js(v_tc_sparse_zero)}]);

verify("align_struct", AlignStruct,
  new AlignStruct({{ head: 5, aligned_byte: 0xC3 }}),
  [{hex_array_js(v_as)}]);

verify("align_msg_m0", AlignMessage,
  new AlignMessage({{ b: true, a: 0, aligned_val: 0x1234, tail: 17 }}),
  [{hex_array_js(v_am0)}]);

verify("align_msg_m1", AlignMessage,
  new AlignMessage({{ b: true, a: 0, aligned_val: 0, tail: 0 }}),
  [{hex_array_js(v_am1)}]);

verify("sparse_struct", SparseStruct,
  new SparseStruct({{ rssi_hist: [0, 0, 0, 0, 0, 5, 8, 11] }}),
  [{hex_array_js(v_ss)}]);

verify("sparse_showcase", SparseShowcase,
  new SparseShowcase({{
    rssi_hist: [0, 0, 0, 0, 0, 5, 8, 11],
    fixed_sparse: [0, 5, 0, 0],
    opt_sparse: [0, 7],
    sparse_bytes_arr: [0, 0x42, 0],
    scalar_sparse: 300,
  }}),
  [{hex_array_js(v_sm)}]);

verify("sparse_showcase_opt_none", SparseShowcase,
  new SparseShowcase({{ rssi_hist: [0, 0, 0, 0, 0, 5, 8, 11] }}),
  [{hex_array_js(v_sm_opt_none)}]);

// Strict validation checks
const ksInf = new KitchenSink({{ f16: 65520.0 }});
const {{ value: decInf }} = KitchenSink.decode(ksInf.encode());
assert.equal(decInf.f16, Infinity);

assert.throws(
  () => new KitchenSink({{ fixed_arr: [0, 0, 0] }}).encode(),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.OUT_OF_RANGE,
);
assert.throws(
  () => new KitchenSink({{ mac: new Uint8Array([1, 2]) }}).encode(),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.OUT_OF_RANGE,
);
assert.throws(
  () => Packet.decode(new Uint8Array([0x04])),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.INVALID_PADDING,
);
assert.throws(
  () => Packet.decode(new Uint8Array([0x03])),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.INVALID_TAG,
);
assert.throws(
  () => Packet.decode(new Uint8Array([])),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.UNEXPECTED_EOF,
);

// Exhaustive 65,536 float16 verification against Python struct("<e")
const kF16Ref = [{", ".join(f"0x{x:08X}" for x in f16_ref)}];
const fb = new ArrayBuffer(4);
const fv = new DataView(fb);
for (let h = 0; h < 65536; h++) {{
  const f = _f16BitsToFloat(h);
  const exp = kF16Ref[h];
  if (exp === 0x7FC00000) {{
    assert.ok(Number.isNaN(f), `float16[0x${{h.toString(16)}}]: expected NaN`);
  }} else {{
    fv.setFloat32(0, f, true);
    const got = fv.getUint32(0, true);
    assert.equal(got, exp, `float16[0x${{h.toString(16)}}]: to_float mismatch`);
    assert.equal(_floatToF16Bits(f), h, `float16[0x${{h.toString(16)}}]: round-trip mismatch`);
  }}
}}

console.log("wire_compat (JS): all vectors + 65536 float16 values bit-identical");
''', encoding="utf-8")
            subprocess.run([args.node, str(js_compat)], check=True)

        # Verify compiler semantic rules: enum must define 0, non-empty enum, direct-import visibility, 0-bit arrays,
        # bare bytes, invalid const bound, non-transitive const import, target-language reserved keywords
        def expect_compile_error(name: str, schema_text: str, needle: str, extra_files: dict[str, str] | None = None) -> None:
            d = tmp / f"neg_{name}"
            d.mkdir(parents=True, exist_ok=True)
            for fn, content in (extra_files or {}).items():
                (d / fn).write_text(content, encoding="utf-8")
            root_f = d / "root.bistro"
            root_f.write_text(schema_text, encoding="utf-8")
            try:
                bistroc.compile_schema(root_f, [d])
                raise AssertionError(f"Expected BistroError({needle!r}) for {name}")
            except bistroc.BistroError as exc:
                assert needle in str(exc), f"{name}: expected {needle!r} in {exc!r}"

        expect_compile_error(
            "enum_no_zero",
            'syntax = "bistro1"; package p; enum E : ubits2 { ONE = 1; TWO = 2; }',
            "must define an enumerator with value 0",
        )
        expect_compile_error(
            "enum_empty",
            'syntax = "bistro1"; package p; enum E : ubits2 {}',
            "at least 1 enumerator",
        )
        expect_compile_error(
            "zero_bit_array",
            'syntax = "bistro1"; package p; struct Empty {} struct S { Empty arr[4]; }',
            "cannot have 0 wire bits",
        )
        expect_compile_error(
            "bare_bytes",
            'syntax = "bistro1"; package p; struct S { bytes raw; }',
            "requires a fixed or bounded length",
        )
        expect_compile_error(
            "bare_string",
            'syntax = "bistro1"; package p; struct S { string s; }',
            "requires a fixed or bounded length",
        )
        expect_compile_error(
            "removed_ascii",
            'syntax = "bistro1"; package p; struct S { ascii a[..4]; }',
            "Unknown type 'ascii'",
        )
        expect_compile_error(
            "removed_truncated",
            'syntax = "bistro1"; package p; struct S { truncated string s[..4]; }',
            "Expected",
        )
        expect_compile_error(
            "old_array_syntax",
            'syntax = "bistro1"; package p; struct S { uint8[4] a; }',
            "Array bounds must follow the field name",
        )
        expect_compile_error(
            "bad_align",
            'syntax = "bistro1"; package p; struct S { align 3; uint8 a; }',
            "align must be one of 2, 4, 8, 16, 32, 64",
        )
        expect_compile_error(
            "bad_reserved_0",
            'syntax = "bistro1"; package p; struct S { reserved 0; uint8 a; }',
            "reserved bit count must be in 1..64",
        )
        expect_compile_error(
            "bad_reserved_65",
            'syntax = "bistro1"; package p; struct S { reserved 65; }',
            "reserved bit count must be in 1..64",
        )
        expect_compile_error(
            "sparse_bytes",
            'syntax = "bistro1"; package p; struct S { sparse bytes b[..4]; }',
            "'sparse' is not allowed on 'bytes'",
        )
        expect_compile_error(
            "sparse_string",
            'syntax = "bistro1"; package p; struct S { sparse string s[..4]; }',
            "'sparse' is not allowed on 'string'",
        )
        expect_compile_error(
            "sparse_bool_array",
            'syntax = "bistro1"; package p; struct S { sparse bool bits[4]; }',
            "must be zeroable with >= 2 zero-form bits",
        )
        expect_compile_error(
            "sparse_nonzero_range_array",
            'syntax = "bistro1"; package p; struct S { sparse int<10, 20> arr[..4]; }',
            "must be zeroable with >= 2 zero-form bits",
        )
        expect_compile_error(
            "fixed_non_multiple_step",
            'syntax = "bistro1"; package p; struct S { fixed<0, 10, 3> x; }',
            "exact integer multiple of step",
        )
        expect_compile_error(
            "flags_dup_bit",
            'syntax = "bistro1"; package p; flags F : ubits4 { A = 1; B = 1; }',
            "Duplicate bit index 1",
        )
        expect_compile_error(
            "flags_bit_oob",
            'syntax = "bistro1"; package p; flags F : ubits4 { A = 4; }',
            "out of range",
        )
        expect_compile_error(
            "bad_const_bound",
            'syntax = "bistro1"; package p; const BAD = 0; struct S { uint8 a[BAD]; }',
            "Array bound must be in 1..254",
        )
        expect_compile_error(
            "bound_over_254",
            'syntax = "bistro1"; package p; struct S { bool a[255]; }',
            "Array bound must be in 1..254",
        )
        expect_compile_error(
            "struct_over_32_fields",
            'syntax = "bistro1"; package p; struct S { ' + " ".join(f"bool f{i};" for i in range(33)) + " }",
            "has 33 named fields (max 32)",
        )
        expect_compile_error(
            "message_over_32_fields",
            'syntax = "bistro1"; package p; message M { ' + " ".join(f"uint8 f{i};" for i in range(33)) + " }",
            "has 33 named fields (max 32)",
        )
        expect_compile_error(
            "union_over_255_variants",
            'syntax = "bistro1"; package p; union U { ' + " ".join(f"V{i};" for i in range(256)) + " }",
            "has 256 variants (max 255)",
        )
        expect_compile_error(
            "packet_over_254_bytes",
            'syntax = "bistro1"; package p; struct S { bytes a[200]; bytes b[55]; }',
            "exceeding the 254-byte (2032-bit) packet limit",
        )
        # Verify 255-variant union and exact 254-byte struct ARE accepted
        ok_lim = tmp / "ok_limits.bistro"
        ok_lim.write_text(
            'syntax = "bistro1"; package p;\n'
            'struct Exact254 { bytes raw[254]; }\n'
            'union U255 { ' + " ".join(f"V{i};" for i in range(255)) + ' }\n',
            encoding="utf-8",
        )
        ok_unit = bistroc.compile_schema(ok_lim)
        assert bistroc.max_bytes(ok_unit.types["p.Exact254"].max_bits) == 254
        assert ok_unit.types["p.U255"].tag_bits == 8
        expect_compile_error(
            "transitive_import",
            'syntax = "bistro1"; package a; import "b.bistro"; struct A { c.Leaf x; }',
            "missing import 'c.bistro'",
            extra_files={
                "b.bistro": 'syntax = "bistro1"; package b; import "c.bistro"; struct B { c.Leaf y; }',
                "c.bistro": 'syntax = "bistro1"; package c; struct Leaf { uint8 v; }',
            },
        )
        expect_compile_error(
            "transitive_const_import",
            'syntax = "bistro1"; package a; import "b.bistro"; struct A { uint8 x[c.CAP]; }',
            "missing import 'c.bistro'",
            extra_files={
                "b.bistro": 'syntax = "bistro1"; package b; import "c.bistro"; struct B { uint8 y[c.CAP]; }',
                "c.bistro": 'syntax = "bistro1"; package c; const CAP = 4;',
            },
        )

        # Target-language keyword collisions must fail cleanly via CLI with exit code 1
        for kw_label, flag_name, field_name in [
            ("cpp_kw", "--cpp-out", "reinterpret_cast"),
            ("cs_kw", "--csharp-out", "to_string"),
            ("py_kw", "--python-out", "lambda"),
            ("js_kw", "--js-out", "instanceof"),
        ]:
            kw_f = tmp / f"{kw_label}.bistro"
            kw_f.write_text(f'syntax = "bistro1"; package p; struct S {{ uint8 {field_name}; }}\n', encoding="utf-8")
            rc_kw = bistroc.main([str(kw_f), flag_name, str(tmp / f"{kw_label}_out")])
            assert rc_kw == 1, f"Expected failure for {kw_label}"

        # Verify Protobuf naming warnings + C++ verbatim names + C# PascalCase names
        clean_unit = bistroc.compile_schema(
            repo / "tests" / "schemas" / "commands.bistro",
            [repo / "tests" / "schemas"],
        )
        assert not clean_unit.warnings, f"Unexpected warnings on clean schema: {clean_unit.warnings}"

        bad_schema = tmp / "bad_names.bistro"
        bad_schema.write_text('''\
syntax = "bistro1";
package BadPkg.Sub;

const bad_const = 4;

enum bad_enum : ubits2 {
  not_upper = 0;
  OK_VAL = 1;
}

struct bad_struct {
  ubits4 BadField;
}

message bad_msg {
  bad_enum MyEnum;
  bad_struct my_s;
}

union bad_union {
  bad_unit;
  bad_msg BadPayload;
}
''', encoding="utf-8")
        bad_unit = bistroc.compile_schema(bad_schema)
        wtext = "\n".join(bad_unit.warnings)
        for expected_sub in [
            "package segment 'BadPkg'",
            "package segment 'Sub'",
            "const name 'bad_const'",
            "enum name 'bad_enum'",
            "enum value 'not_upper'",
            "struct name 'bad_struct'",
            "field 'BadField'",
            "message name 'bad_msg'",
            "field 'MyEnum'",
            "union name 'bad_union'",
            "unit variant 'bad_unit'",
            "variant 'BadPayload'",
        ]:
            assert expected_sub in wtext, f"Missing warning {expected_sub!r} in:\n{wtext}"

        # Verify CLI emits warnings to stderr and still exits 0, preserving C++ names and PascalCasing C# names
        bad_cpp = tmp / "bad_cpp"
        bad_cs = tmp / "bad_cs"
        proc = subprocess.run(
            [
                sys.executable, str(repo / "tools" / "bistroc.py"),
                str(bad_schema),
                "--cpp-out", str(bad_cpp),
                "--csharp-out", str(bad_cs),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "bistroc: warning:" in proc.stderr, "Expected bistroc warnings on stderr"

        cpp_out = (bad_cpp / "bad_names.bistro.hpp").read_text(encoding="utf-8")
        for sym in ["namespace BadPkg::Sub", "enum class bad_enum", "not_upper = 0", "OK_VAL = 1",
                    "struct bad_struct", "BadField", "struct bad_msg", "MyEnum", "struct bad_union",
                    "bad_unit = 0", "BadPayload = 1", "make_bad_unit", "make_BadPayload"]:
            assert sym in cpp_out, f"C++ should preserve {sym!r}"

        cs_out = (bad_cs / "BadNames.Bistro.g.cs").read_text(encoding="utf-8")
        for sym in ["namespace BadPkg.Sub;", "public enum BadEnum", "NotUpper = 0", "OkVal = 1",
                    "public struct BadStruct", "public byte BadField;", "public struct BadMsg",
                    "public BadEnum MyEnum;", "public BadStruct MyS;", "public struct BadUnion",
                    "BadUnit = 0", "BadPayload = 1", "FromBadUnit()", "FromBadPayload("]:
            assert sym in cs_out, f"C# should use PascalCase {sym!r}"

        # Verify --clang-format: skips with warning when unavailable, runs -i when available
        import os
        cf_missing_out = tmp / "cf_missing"
        env_no_cf = os.environ.copy()
        env_no_cf["PATH"] = str(tmp / "empty_path")
        (tmp / "empty_path").mkdir(exist_ok=True)
        proc_no_cf = subprocess.run(
            [
                sys.executable, str(repo / "tools" / "bistroc.py"),
                str(repo / "tests" / "schemas" / "commands.bistro"),
                "-I", str(repo / "tests" / "schemas"),
                "--cpp-out", str(cf_missing_out),
                "--clang-format",
            ],
            capture_output=True,
            text=True,
            env=env_no_cf,
            check=True,
        )
        assert "clang-format" in proc_no_cf.stderr and "warning:" in proc_no_cf.stderr
        assert (cf_missing_out / "commands.bistro.hpp").is_file()

        mock_bin = tmp / "mock_bin"
        mock_bin.mkdir(exist_ok=True)
        mock_cf = mock_bin / "clang-format"
        mock_cf.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "from pathlib import Path\n"
            "assert sys.argv[1] == '-i'\n"
            "for p in sys.argv[2:]:\n"
            "    fp = Path(p)\n"
            "    fp.write_text('// formatted\\n' + fp.read_text(encoding='utf-8'), encoding='utf-8')\n",
            encoding="utf-8",
        )
        mock_cf.chmod(0o755)
        cf_present_out = tmp / "cf_present"
        env_with_cf = os.environ.copy()
        env_with_cf["PATH"] = f"{mock_bin}{os.pathsep}{env_with_cf.get('PATH', '')}"
        proc_cf = subprocess.run(
            [
                sys.executable, str(repo / "tools" / "bistroc.py"),
                str(repo / "tests" / "schemas" / "commands.bistro"),
                "-I", str(repo / "tests" / "schemas"),
                "--cpp-out", str(cf_present_out),
                "--clang-format",
            ],
            capture_output=True,
            text=True,
            env=env_with_cf,
            check=True,
        )
        assert proc_cf.stderr == "", f"Unexpected stderr with clang-format present: {proc_cf.stderr}"
        assert (cf_present_out / "common.bistro.hpp").read_text(encoding="utf-8").startswith("// formatted\n")
        assert (cf_present_out / "commands.bistro.hpp").read_text(encoding="utf-8").startswith("// formatted\n")

        # Verify default schema-order layout vs --pack-layout padding-minimizing field reordering (identical wire output!)
        pad_schema = tmp / "padded.bistro"
        pad_schema.write_text('''\
syntax = "bistro1";
package layout.test;

message Padded {
  bool a;
  uint64 b;
  bool c;
  uint32 d;
  bool e;
  uint16 f;
}
''', encoding="utf-8")
        pad_reord = tmp / "pad_reord"
        pad_strict = tmp / "pad_strict"
        pad_py = tmp / "pad_py"
        subprocess.run(
            [sys.executable, str(repo / "tools" / "bistroc.py"), str(pad_schema),
             "--cpp-out", str(pad_reord), "--pack-layout", "--python-out", str(pad_py)],
            check=True,
        )
        subprocess.run(
            [sys.executable, str(repo / "tools" / "bistroc.py"), str(pad_schema),
             "--cpp-out", str(pad_strict)],
            check=True,
        )
        sys.path.insert(0, str(pad_py))
        import padded_bistro as pb_mod
        pad_wire = pb_mod.Padded(a=True, b=0x1122334455667788, c=False, d=0x123456, e=True, f=500).encode()

        for label, inc_dir, expected_size, init_expr in [
            (
                "reordered",
                pad_reord,
                24,
                "{ .b = 0x1122334455667788ULL, .d = 0x123456u, .f = 500u, .a = true, .c = false, .e = true }",
            ),
            (
                "strict_order",
                pad_strict,
                32,
                "{ .a = true, .b = 0x1122334455667788ULL, .c = false, .d = 0x123456u, .e = true, .f = 500u }",
            ),
        ]:
            src_p = tmp / f"check_{label}.cpp"
            exe_p = tmp / f"check_{label}"
            src_p.write_text(f'''\
#include <array>
#include <span>
#include "padded.bistro.hpp"

int main()
{{
	using layout::test::Padded;
	static_assert( sizeof( Padded ) == {expected_size} );
	const Padded tx{init_expr};
	std::array<uint8_t, bistro::traits<Padded>::max_bytes> wire{{}};
	const auto w = bistro::encode( tx, wire );
	const std::array<uint8_t, {len(pad_wire)}> exp{{ {hex_array(pad_wire)} }};
	if ( !w || *w != exp.size() )
		return 1;
	for ( size_t i = 0; i < exp.size(); ++i )
		if ( wire[i] != exp[i] )
			return 2;
	Padded rx{{}};
	const auto r = bistro::decode( exp, rx );
	return ( r && *r == exp.size() && rx == tx ) ? 0 : 3;
}}
''', encoding="utf-8")
            subprocess.run(
                [args.cxx, "-std=c++23", "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra", "-Werror",
                 f"-I{repo / 'src'}", f"-I{inc_dir}", str(src_p), "-o", str(exe_p)],
                check=True,
            )
            subprocess.run([str(exe_p)], check=True)

        # Verify enum underlying types: uint8/16/32/64, int8/16/32/64, sbits2..64 (Python + C++ + C#)
        expect_compile_error(
            "enum_neg_unsigned",
            'syntax = "bistro1"; package t; enum E : uint8 { ZERO = 0; NEG = -1; }',
            "out of range",
        )
        expect_compile_error(
            "enum_sbits5_low",
            'syntax = "bistro1"; package t; enum E : sbits5 { ZERO = 0; BAD = -17; }',
            "out of range",
        )
        expect_compile_error(
            "enum_sbits5_high",
            'syntax = "bistro1"; package t; enum E : sbits5 { ZERO = 0; BAD = 16; }',
            "out of range",
        )
        expect_compile_error(
            "enum_bad_type",
            'syntax = "bistro1"; package t; enum E : float { ZERO = 0; }',
            "Enum underlying type",
        )
        expect_compile_error(
            "enum_sbits1",
            'syntax = "bistro1"; package t; enum E : sbits1 { ZERO = 0; }',
            "Enum underlying type",
        )

        # Verify uint8 == ubits8 and int8 == sbits8 exact alias SchemaHash equivalence
        alias_a = tmp / "alias_a.bistro"
        alias_b = tmp / "alias_b.bistro"
        alias_a.write_text(
            'syntax = "bistro1"; package alias.test;\n'
            'enum U : uint8 { ZERO = 0; HI = 255; }\n'
            'enum S : int8 { MIN = -128; ZERO = 0; MAX = 127; }\n',
            encoding="utf-8",
        )
        alias_b.write_text(
            'syntax = "bistro1"; package alias.test;\n'
            'enum U : ubits8 { ZERO = 0; HI = 255; }\n'
            'enum S : sbits8 { MIN = -128; ZERO = 0; MAX = 127; }\n',
            encoding="utf-8",
        )
        assert bistroc.compile_schema(alias_a).schema_hash == bistroc.compile_schema(alias_b).schema_hash

        enum_schema = tmp / "enum_types.bistro"
        enum_schema.write_text('''\
syntax = "bistro1";
package enum_types.test;

enum Eu8 : uint8 {
  ZERO = 0;
  MAX = 255;
}

enum Ei8 : int8 {
  MIN = -128;
  NEG = -1;
  ZERO = 0;
  MAX = 127;
}

enum Es5 : sbits5 {
  MIN = -16;
  NEG = -1;
  ZERO = 0;
  MAX = 15;
}

enum Eu16 : uint16 {
  ZERO = 0;
  SMALL = 200;
  MAX = 65535;
}

enum Ei16 : int16 {
  MIN = -32768;
  NEG = -1;
  ZERO = 0;
  MAX = 32767;
}

enum Eu32 : uint32 {
  ZERO = 0;
  BIG = 4000000000;
}

enum Ei32 : int32 {
  MIN = -2147483648;
  NEG = -5;
  ZERO = 0;
  MAX = 2147483647;
}

enum Eu64 : uint64 {
  ZERO = 0;
  MAX = 18446744073709551615;
}

enum Ei64 : int64 {
  MIN = -9223372036854775808;
  NEG = -1;
  ZERO = 0;
  MAX = 9223372036854775807;
}

message AllEnums {
  Eu8 u8;
  Ei8 i8;
  Es5 s5;
  Eu16 u16;
  Ei16 i16;
  Eu32 u32;
  Ei32 i32;
  Eu64 u64;
  Ei64 i64;
}

struct SingleVarEnum {
  Eu16 val;
}

struct SingleSignedEnum {
  Es5 val;
}
''', encoding="utf-8")
        enum_cpp = tmp / "enum_cpp"
        enum_cs = tmp / "enum_cs"
        enum_py = tmp / "enum_py"
        enum_js = tmp / "enum_js"
        subprocess.run(
            [sys.executable, str(repo / "tools" / "bistroc.py"), str(enum_schema),
             "--cpp-out", str(enum_cpp), "--csharp-out", str(enum_cs),
             "--python-out", str(enum_py), "--js-out", str(enum_js)],
            check=True,
        )
        sys.path.insert(0, str(enum_py))
        import enum_types_bistro as et_mod

        ev_zero = et_mod.AllEnums().encode()
        ev_small = et_mod.AllEnums(
            u8=et_mod.Eu8.MAX,
            i8=et_mod.Ei8.NEG,
            s5=et_mod.Es5.NEG,
            u16=et_mod.Eu16.SMALL,
            i16=et_mod.Ei16.NEG,
            u32=et_mod.Eu32.ZERO,
            i32=et_mod.Ei32.NEG,
            u64=et_mod.Eu64.ZERO,
            i64=et_mod.Ei64.NEG,
        ).encode()
        ev_extreme = et_mod.AllEnums(
            u8=et_mod.Eu8.MAX,
            i8=et_mod.Ei8.MIN,
            s5=et_mod.Es5.MIN,
            u16=et_mod.Eu16.MAX,
            i16=et_mod.Ei16.MIN,
            u32=et_mod.Eu32.BIG,
            i32=et_mod.Ei32.MIN,
            u64=et_mod.Eu64.MAX,
            i64=et_mod.Ei64.MIN,
        ).encode()

        # Verify Python round-trip + error checks
        for obj, wire in [
            (et_mod.AllEnums(), ev_zero),
            (et_mod.AllEnums(u8=et_mod.Eu8.MAX, i8=et_mod.Ei8.NEG, s5=et_mod.Es5.NEG,
                             u16=et_mod.Eu16.SMALL, i16=et_mod.Ei16.NEG, u32=et_mod.Eu32.ZERO,
                             i32=et_mod.Ei32.NEG, u64=et_mod.Eu64.ZERO, i64=et_mod.Ei64.NEG), ev_small),
            (et_mod.AllEnums(u8=et_mod.Eu8.MAX, i8=et_mod.Ei8.MIN, s5=et_mod.Es5.MIN,
                             u16=et_mod.Eu16.MAX, i16=et_mod.Ei16.MIN, u32=et_mod.Eu32.BIG,
                             i32=et_mod.Ei32.MIN, u64=et_mod.Eu64.MAX, i64=et_mod.Ei64.MIN), ev_extreme),
        ]:
            dec, n = et_mod.AllEnums.decode(wire)
            assert dec == obj and n == len(wire)

        # Overlong Bounded LEB128 uint16 varint: [0x80, 0x00] -> INVALID_VARINT
        noncanon_wire = bytes([0x80, 0x00])
        try:
            et_mod.SingleVarEnum.decode(noncanon_wire)
            raise AssertionError("Expected INVALID_VARINT in Python")
        except et_mod.BistroCodecError as exc:
            assert exc.code == et_mod.BistroErrorCode.INVALID_VARINT

        # Invalid enum value on SingleSignedEnum: -2 in 5-bit two's complement (0b11110)
        w_bad_s5 = et_mod._BitWriter()
        w_bad_s5.write_bits(0b11110, 5)
        bad_s5_wire = w_bad_s5.finish()
        try:
            et_mod.SingleSignedEnum.decode(bad_s5_wire)
            raise AssertionError("Expected INVALID_ENUM in Python")
        except et_mod.BistroCodecError as exc:
            assert exc.code == et_mod.BistroErrorCode.INVALID_ENUM

        # Verify C++ bit-identical encode/decode + errors + -Wsign-conversion
        enum_cpp_src = tmp / "check_enums.cpp"
        enum_cpp_exe = tmp / "check_enums"
        enum_cpp_src.write_text(f'''\
#include <array>
#include <span>
#include <type_traits>
#include "enum_types.bistro.hpp"

using namespace enum_types::test;

static_assert( std::is_same_v<std::underlying_type_t<Eu8>, uint8_t> );
static_assert( std::is_same_v<std::underlying_type_t<Ei8>, int8_t> );
static_assert( std::is_same_v<std::underlying_type_t<Es5>, int8_t> );
static_assert( std::is_same_v<std::underlying_type_t<Eu16>, uint16_t> );
static_assert( std::is_same_v<std::underlying_type_t<Ei16>, int16_t> );
static_assert( std::is_same_v<std::underlying_type_t<Eu32>, uint32_t> );
static_assert( std::is_same_v<std::underlying_type_t<Ei32>, int32_t> );
static_assert( std::is_same_v<std::underlying_type_t<Eu64>, uint64_t> );
static_assert( std::is_same_v<std::underlying_type_t<Ei64>, int64_t> );
static_assert( kSchemaHash == 0x{et_mod.SCHEMA_HASH:08X}u );

static bool check_vec( const AllEnums& tx, std::span<const uint8_t> exp )
{{
	std::array<uint8_t, bistro::traits<AllEnums>::max_bytes> wire{{}};
	const auto w = bistro::encode( tx, wire );
	if ( !w || *w != exp.size() )
		return false;
	for ( size_t i = 0; i < exp.size(); ++i )
		if ( wire[i] != exp[i] )
			return false;
	AllEnums rx{{}};
	const auto r = bistro::decode( exp, rx );
	return r && *r == exp.size() && rx == tx;
}}

int main()
{{
	const std::array<uint8_t, {len(ev_zero)}> exp_zero{{ {hex_array(ev_zero)} }};
	const std::array<uint8_t, {len(ev_small)}> exp_small{{ {hex_array(ev_small)} }};
	const std::array<uint8_t, {len(ev_extreme)}> exp_extreme{{ {hex_array(ev_extreme)} }};

	AllEnums v_zero{{}};
	AllEnums v_small{{}};
	v_small.u8 = Eu8::MAX; v_small.i8 = Ei8::NEG; v_small.s5 = Es5::NEG;
	v_small.u16 = Eu16::SMALL; v_small.i16 = Ei16::NEG; v_small.u32 = Eu32::ZERO;
	v_small.i32 = Ei32::NEG; v_small.u64 = Eu64::ZERO; v_small.i64 = Ei64::NEG;

	AllEnums v_extreme{{}};
	v_extreme.u8 = Eu8::MAX; v_extreme.i8 = Ei8::MIN; v_extreme.s5 = Es5::MIN;
	v_extreme.u16 = Eu16::MAX; v_extreme.i16 = Ei16::MIN; v_extreme.u32 = Eu32::BIG;
	v_extreme.i32 = Ei32::MIN; v_extreme.u64 = Eu64::MAX; v_extreme.i64 = Ei64::MIN;

	if ( !check_vec( v_zero, exp_zero ) ) return 1;
	if ( !check_vec( v_small, exp_small ) ) return 2;
	if ( !check_vec( v_extreme, exp_extreme ) ) return 3;

	// Out-of-range encode for signed & varint enums
	std::array<uint8_t, 16> tmp{{}};
	SingleSignedEnum bad_s{{ .val = static_cast<Es5>( -2 ) }};
	if ( const auto e = bistro::encode( bad_s, tmp ); e || e.error() != bistro::error::OUT_OF_RANGE )
		return 4;
	SingleVarEnum bad_v{{ .val = static_cast<Eu16>( 42 ) }};
	if ( const auto e = bistro::encode( bad_v, tmp ); e || e.error() != bistro::error::OUT_OF_RANGE )
		return 5;

	// Non-canonical varint decode -> INVALID_VARINT
	const std::array<uint8_t, {len(noncanon_wire)}> nc_wire{{ {hex_array(noncanon_wire)} }};
	SingleVarEnum dec_v{{}};
	if ( const auto r = bistro::decode( nc_wire, dec_v ); r || r.error() != bistro::error::INVALID_VARINT )
		return 6;

	// Invalid signed enum decode -> INVALID_ENUM
	const std::array<uint8_t, {len(bad_s5_wire)}> bs_wire{{ {hex_array(bad_s5_wire)} }};
	SingleSignedEnum dec_s{{}};
	if ( const auto r = bistro::decode( bs_wire, dec_s ); r || r.error() != bistro::error::INVALID_ENUM )
		return 7;

	return 0;
}}
''', encoding="utf-8")
        subprocess.run(
            [args.cxx, "-std=c++23", "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra", "-Werror", "-Wsign-conversion",
             f"-I{repo / 'src'}", f"-I{enum_cpp}", str(enum_cpp_src), "-o", str(enum_cpp_exe)],
            check=True,
        )
        subprocess.run([str(enum_cpp_exe)], check=True)

        # Verify C# bit-identical encode/decode + errors for all enum underlying types
        if args.dotnet and Path(args.dotnet).exists():
            tfm = _detect_dotnet_tfm(args.dotnet)
            cs_enum_dir = tmp / "cs_enum_proj"
            cs_enum_dir.mkdir()
            (cs_enum_dir / "CsEnums.csproj").write_text(f'''\
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>{tfm}</TargetFramework>
    <Nullable>enable</Nullable>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="{repo / 'src' / 'Bistro.NET' / 'Bistro.NET.csproj'}" />
    <Compile Include="{enum_cs / '*.cs'}" />
  </ItemGroup>
</Project>
''', encoding="utf-8")
            (cs_enum_dir / "Program.cs").write_text(f'''\
using System;
using Bistro;
using EnumTypes.Test;

static class Program
{{
    static bool Verify(string name, AllEnums tx, byte[] exp)
    {{
        Span<byte> wire = stackalloc byte[AllEnums.MaxBytes];
        var e = tx.Encode(wire, out int written);
        if (e != BistroError.Ok || written != exp.Length || !wire.Slice(0, written).SequenceEqual(exp))
        {{
            Console.Error.WriteLine($"FAIL encode {{name}}: err={{e}} written={{written}}");
            return false;
        }}
        var d = AllEnums.Decode(exp, out var rx, out int read);
        if (d != BistroError.Ok || read != exp.Length || rx != tx)
        {{
            Console.Error.WriteLine($"FAIL decode {{name}}: err={{d}} read={{read}}");
            return false;
        }}
        return true;
    }}

    static int Main()
    {{
        uint schemaHash = BistroSchema.SchemaHash;
        if (schemaHash != 0x{et_mod.SCHEMA_HASH:08X}u) return 1;
        bool ok = true;
        ok &= Verify("zero", default, new byte[] {{ {hex_array_cs(ev_zero)} }});
        ok &= Verify("small", new AllEnums
        {{
            U8 = Eu8.Max, I8 = Ei8.Neg, S5 = Es5.Neg,
            U16 = Eu16.Small, I16 = Ei16.Neg, U32 = Eu32.Zero,
            I32 = Ei32.Neg, U64 = Eu64.Zero, I64 = Ei64.Neg,
        }}, new byte[] {{ {hex_array_cs(ev_small)} }});
        ok &= Verify("extreme", new AllEnums
        {{
            U8 = Eu8.Max, I8 = Ei8.Min, S5 = Es5.Min,
            U16 = Eu16.Max, I16 = Ei16.Min, U32 = Eu32.Big,
            I32 = Ei32.Min, U64 = Eu64.Max, I64 = Ei64.MIN,
        }}, new byte[] {{ {hex_array_cs(ev_extreme)} }});

        Span<byte> buf = stackalloc byte[16];
        var badS = new SingleSignedEnum {{ Val = (Es5)(-2) }};
        if (badS.Encode(buf, out _) != BistroError.OutOfRange) return 2;
        var badV = new SingleVarEnum {{ Val = (Eu16)42 }};
        if (badV.Encode(buf, out _) != BistroError.OutOfRange) return 3;

        var ncWire = new byte[] {{ {hex_array_cs(noncanon_wire)} }};
        if (SingleVarEnum.Decode(ncWire, out _, out _) != BistroError.InvalidVarint) return 4;
        var bsWire = new byte[] {{ {hex_array_cs(bad_s5_wire)} }};
        if (SingleSignedEnum.Decode(bsWire, out _, out _) != BistroError.InvalidEnum) return 5;

        return ok ? 0 : 6;
    }}
}}
'''.replace("Ei64.MIN", "Ei64.Min"), encoding="utf-8")
            build_cmd = [
                args.dotnet, "build", str(cs_enum_dir / "CsEnums.csproj"),
                "-c", "Release",
                f"-p:BistroTargetFramework={tfm}",
                "-p:UseAppHost=false",
                "-p:NuGetAudit=false",
                f"-p:CustomAfterMicrosoftCommonTargets={offline_targets}",
            ]
            packs_dir = Path("/usr/share/dotnet/packs")
            if packs_dir.is_dir():
                build_cmd.append(f"-p:RestoreSources={packs_dir}")
            subprocess.run(build_cmd, check=True, env=env)
            subprocess.run(
                [args.dotnet, str(cs_enum_dir / "bin" / "Release" / tfm / "CsEnums.dll")],
                check=True,
                env=env,
            )

        if args.node:
            (enum_js / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            js_enum_test = enum_js / "check_enums.mjs"
            js_enum_test.write_text(f'''\
import assert from "node:assert/strict";
import {{
  SCHEMA_HASH, Eu8, Ei8, Es5, Eu16, Ei16, Eu32, Ei32, Eu64, Ei64,
  AllEnums, SingleVarEnum, SingleSignedEnum, BistroCodecError, BistroErrorCode,
}} from "./enum_types.bistro.js";

assert.equal(SCHEMA_HASH, 0x{et_mod.SCHEMA_HASH:08X});
assert.equal(typeof Eu64.MAX, "bigint");
assert.equal(typeof Ei64.MIN, "bigint");

function verify(name, tx, exp) {{
  const wire = tx.encode();
  assert.deepEqual([...wire], exp, `${{name}}: encode mismatch`);
  const {{ value: rx, bytesRead }} = AllEnums.decode(new Uint8Array(exp));
  assert.equal(bytesRead, exp.length);
  assert.deepEqual([...rx.encode()], exp, `${{name}}: re-encode mismatch`);
}}

verify("zero", new AllEnums(), [{hex_array_js(ev_zero)}]);
verify("small", new AllEnums({{
  u8: Eu8.MAX, i8: Ei8.NEG, s5: Es5.NEG,
  u16: Eu16.SMALL, i16: Ei16.NEG, u32: Eu32.ZERO,
  i32: Ei32.NEG, u64: Eu64.ZERO, i64: Ei64.NEG,
}}), [{hex_array_js(ev_small)}]);
verify("extreme", new AllEnums({{
  u8: Eu8.MAX, i8: Ei8.MIN, s5: Es5.MIN,
  u16: Eu16.MAX, i16: Ei16.MIN, u32: Eu32.BIG,
  i32: Ei32.MIN, u64: Eu64.MAX, i64: Ei64.MIN,
}}), [{hex_array_js(ev_extreme)}]);

assert.throws(
  () => new SingleSignedEnum({{ val: -2 }}).encode(),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.OUT_OF_RANGE,
);
assert.throws(
  () => new SingleVarEnum({{ val: 42 }}).encode(),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.OUT_OF_RANGE,
);
assert.throws(
  () => SingleVarEnum.decode(new Uint8Array([{hex_array_js(noncanon_wire)}])),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.INVALID_VARINT,
);
assert.throws(
  () => SingleSignedEnum.decode(new Uint8Array([{hex_array_js(bad_s5_wire)}])),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.INVALID_ENUM,
);
''', encoding="utf-8")
            subprocess.run([args.node, str(js_enum_test)], check=True)

        # Verify subdirectory imports preserve relative paths in C++ #include AND Python subpackages
        # (including same-stem files in root vs subdirectory!)
        sub_root = tmp / "sub_schemas"
        (sub_root / "legacy").mkdir(parents=True)
        (sub_root / "legacy" / "types.bistro").write_text('''\
syntax = "bistro1";
package legacy;

enum Mode : uint8 {
  IDLE = 0;
  RUN = 1;
}
''', encoding="utf-8")
        (sub_root / "legacy" / "commands.bistro").write_text('''\
syntax = "bistro1";
package legacy;
import "types.bistro";

struct LegacyCmd {
  Mode mode;
  uint8 arg;
}
''', encoding="utf-8")
        (sub_root / "commands.bistro").write_text('''\
syntax = "bistro1";
package bist;
import "legacy/commands.bistro";

message Wrapper {
  legacy.LegacyCmd cmd;
}
''', encoding="utf-8")
        sub_cpp = tmp / "sub_cpp"
        sub_py = tmp / "sub_py"
        sub_js = tmp / "sub_js"
        subprocess.run(
            [sys.executable, str(repo / "tools" / "bistroc.py"),
             str(sub_root / "commands.bistro"), "--cpp-out", str(sub_cpp),
             "--python-out", str(sub_py), "--js-out", str(sub_js)],
            check=True,
        )
        bist_hpp = (sub_cpp / "commands.bistro.hpp").read_text(encoding="utf-8")
        legacy_hpp = (sub_cpp / "legacy" / "commands.bistro.hpp").read_text(encoding="utf-8")
        assert '#include "legacy/commands.bistro.hpp"' in bist_hpp, bist_hpp
        assert '#include "types.bistro.hpp"' in legacy_hpp, legacy_hpp
        assert (sub_cpp / "legacy" / "types.bistro.hpp").is_file()
        assert (sub_py / "legacy" / "__init__.py").is_file()
        assert (sub_py / "legacy" / "commands_bistro.py").is_file()
        assert (sub_js / "legacy" / "types.bistro.js").is_file()
        assert (sub_js / "legacy" / "commands.bistro.js").is_file()
        if args.node:
            (sub_js / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            sub_js_test = sub_js / "check_sub.mjs"
            sub_js_test.write_text('''\
import assert from "node:assert/strict";
import { Wrapper } from "./commands.bistro.js";
import { LegacyCmd } from "./legacy/commands.bistro.js";
import { Mode } from "./legacy/types.bistro.js";

const tx = new Wrapper({ cmd: new LegacyCmd({ mode: Mode.RUN, arg: 42 }) });
const wire = tx.encode();
const { value: rx, bytesRead } = Wrapper.decode(wire);
assert.equal(bytesRead, wire.length);
assert.equal(rx.cmd.mode, Mode.RUN);
assert.equal(rx.cmd.arg, 42);
''', encoding="utf-8")
            subprocess.run([args.node, str(sub_js_test)], check=True)

            # Verify 32-field message ceiling (bit 31 unsigned mask path, M = 32) matches Python bit-for-bit
            wide_schema = tmp / "wide_msg.bistro"
            wide_fields = "\n".join(f"  uint8 f{i};" for i in range(32))
            wide_schema.write_text(
                f'syntax = "bistro1";\npackage wide.test;\nmessage WideMsg {{\n{wide_fields}\n}}\n',
                encoding="utf-8",
            )
            wide_py = tmp / "wide_py"
            wide_js = tmp / "wide_js"
            subprocess.run(
                [sys.executable, str(repo / "tools" / "bistroc.py"), str(wide_schema),
                 "--python-out", str(wide_py), "--js-out", str(wide_js)],
                check=True,
            )
            sys.path.insert(0, str(wide_py))
            import wide_msg_bistro as wm_mod
            w_sparse = wm_mod.WideMsg(f0=11, f15=22, f31=33).encode()
            w_full = wm_mod.WideMsg(**{f"f{i}": (i + 1) for i in range(32)}).encode()
            (wide_js / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            wide_test = wide_js / "check_wide.mjs"
            wide_test.write_text(f'''\
import assert from "node:assert/strict";
import {{ WideMsg }} from "./wide_msg.bistro.js";

const s = new WideMsg({{ f0: 11, f15: 22, f31: 33 }});
const sWire = s.encode();
assert.deepEqual([...sWire], [{hex_array_js(w_sparse)}]);
const {{ value: sDec, bytesRead: sN }} = WideMsg.decode(sWire);
assert.equal(sN, sWire.length);
assert.equal(sDec.f0, 11);
assert.equal(sDec.f15, 22);
assert.equal(sDec.f31, 33);
assert.equal(sDec.f1, 0);

const fullInit = {{}};
for (let i = 0; i < 32; i++) fullInit[`f${{i}}`] = i + 1;
const fWire = new WideMsg(fullInit).encode();
assert.deepEqual([...fWire], [{hex_array_js(w_full)}]);
const {{ value: fDec, bytesRead: fN }} = WideMsg.decode(fWire);
assert.equal(fN, fWire.length);
assert.equal(fDec.f31, 32);
''', encoding="utf-8")
            subprocess.run([args.node, str(wide_test)], check=True)

        sub_check_src = tmp / "check_sub_inc.cpp"
        sub_check_exe = tmp / "check_sub_inc"
        sub_check_src.write_text('''\
#include <array>
#include "commands.bistro.hpp"

int main()
{
	bist::Wrapper tx{ .cmd = { .mode = legacy::Mode::RUN, .arg = 42 } };
	std::array<uint8_t, bistro::traits<bist::Wrapper>::max_bytes> wire{};
	const auto w = bistro::encode( tx, wire );
	if ( !w ) return 1;
	bist::Wrapper rx{};
	const auto r = bistro::decode( std::span<const uint8_t>( wire.data(), *w ), rx );
	return ( r && *r == *w && rx == tx ) ? 0 : 2;
}
''', encoding="utf-8")
        subprocess.run(
            [args.cxx, "-std=c++23", "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra", "-Werror",
             f"-I{repo / 'src'}", f"-I{sub_cpp}", str(sub_check_src), "-o", str(sub_check_exe)],
            check=True,
        )
        subprocess.run([str(sub_check_exe)], check=True)

        # -------------------------------------------------------------------
        # Comprehensive review regression matrix (Python, C++23, C#, JS, Playground)
        # -------------------------------------------------------------------
        expect_compile_error(
            "qnorm_overflow_f32",
            'syntax = "bistro1"; package p; struct S { qnorm8<0, 1e39> x; }',
            "finite float32",
        )
        expect_compile_error(
            "fixed_overflow_steps",
            'syntax = "bistro1"; package p; struct S { fixed<0, 1e30, 1> x; }',
            "step count",
        )
        expect_compile_error(
            "fixed_inexact_28digits",
            'syntax = "bistro1"; package p; struct S { fixed<1e-30, 1.0, 0.1> x; }',
            "exact integer multiple",
        )
        expect_compile_error(
            "fixed_huge_exponent",
            'syntax = "bistro1"; package p; struct S { fixed<0, 1e9999999, 1> x; }',
            "exponent",
        )
        expect_compile_error(
            "leading_zero_ubits",
            'syntax = "bistro1"; package p; struct S { ubits08 x; }',
            "Invalid leading zero",
        )
        expect_compile_error(
            "flags_neg_zero",
            'syntax = "bistro1"; package p; flags F : uint8 { A = -0; }',
            "Expected INT",
        )

        # Exact mod-64 align zero_bits & max_bits analysis + keyword package FQN
        kw_dir = tmp / "kw_pkg"
        kw_dir.mkdir(parents=True)
        (kw_dir / "dep.bistro").write_text(
            'syntax = "bistro1"; package optional.sub;\n'
            'struct AlignedFlag { align 8; bool b; align 8; }\n',
            encoding="utf-8",
        )
        (kw_dir / "main.bistro").write_text(
            'syntax = "bistro1"; package app.main; import "dep.bistro";\n'
            'message UseAligned { sparse optional.sub.AlignedFlag af; }\n'
            'struct ExactAligned254 { align 64; bytes payload[254]; }\n',
            encoding="utf-8",
        )
        kw_unit = bistroc.compile_schema(kw_dir / "main.bistro", [kw_dir])
        assert kw_unit.types["optional.sub.AlignedFlag"].zero_bits == 8
        assert kw_unit.types["app.main.ExactAligned254"].max_bits == 2032

        # Host struct sizeof(T) > 4095 (> 12-bit cap) valid v1 schema in C++
        large_schema = tmp / "large_host.bistro"
        large_schema.write_text(
            'syntax = "bistro1";\npackage large.host;\n'
            'struct BigRam {\n'
            '  int<1000000000000, 1000000000001> a[254];\n'
            '  int<1000000000000, 1000000000001> b[254];\n'
            '  int<1000000000000, 1000000000001> c[254];\n'
            '}\n',
            encoding="utf-8",
        )
        large_cpp = tmp / "large_cpp"
        assert bistroc.main([str(large_schema), "--cpp-out", str(large_cpp)]) == 0

        reg_schema_text = '''\
syntax = "bistro1";
package reg.test;

enum Eu31 : ubits31 {
  ZERO = 0;
  TOP = 0x7FFFFFFF;
}

enum Es32 : int32 {
  ZERO = 0;
  BIG_NEG = -2000000000;
}

flags F32 : ubits32 {
  B0 = 0;
  B31 = 31;
}

flags F40 : ubits40 {
  B0 = 0;
  B31 = 31;
  B39 = 39;
}

flags F64 : ubits64 {
  B0 = 0;
  B63 = 63;
}

struct OptHolder {
  uint8 v;
}

union InnerUnion {
  UnitA;
  uint8 byte_val;
}

union ComplexUnion {
  Empty;
  optional uint16 opt_u16;
  uint8 bounded_u8[..4];
  uint8 fixed_u8[3];
  InnerUnion nested;
  optional OptHolder opt_holder;
}

message M1Align {
  uint8 items[..2];
  align 2;
}

struct Pad64 {
  ubits3 head;
  reserved 40;
  align 64;
  uint8 tail;
  qnorm8<-1e18, 1.0> qn_extreme;
  reserved 64;
}

message RegPacket {
  clamped fixed<1.3, 1.4, 0.00000001> fx_pos;
  clamped fixed<-0.1, -0.095, 0.0000000005> fx_neg;
  fixed<-0.3, 0.3, 0.1> fx_zero;
  qnorm8<-10.0, 1.0> qn_asym;
  string str_short[..4];
  ubits31 u31;
  Eu31 e31;
  Es32 es32;
  align 64;
  F32 f32;
  F40 f40;
  F64 f64;
  clamped ubits8 cu8;
  sparse clamped ubits8 scu8;
  int<-9223372036854775808, 9223372036854775807> i64_full;
  int<0, 18446744073709551615> u64_full;
  ComplexUnion cu;
}
'''
        reg_schema = tmp / "regressions.bistro"
        reg_schema.write_text(reg_schema_text, encoding="utf-8")
        reg_cpp = tmp / "reg_cpp"
        reg_py = tmp / "reg_py"
        reg_cs = tmp / "reg_cs"
        reg_js = tmp / "reg_js"
        reg_args = [
            str(reg_schema),
            "--cpp-out", str(reg_cpp),
            "--python-out", str(reg_py),
        ]
        if args.dotnet:
            reg_args += ["--csharp-out", str(reg_cs)]
        if args.node:
            reg_args += ["--js-out", str(reg_js)]
        assert bistroc.main(reg_args) == 0

        sys.path.insert(0, str(reg_py))
        import regressions_bistro as reg_mod

        # Vector 1: M1Align empty (Mode 1) & non-empty (Mode 0, F-09 regression)
        m1_empty_wire = reg_mod.M1Align(items=[]).encode()
        m1_nonempty_wire = reg_mod.M1Align(items=[42]).encode()
        assert reg_mod.M1Align.decode(m1_empty_wire)[0].items == []
        assert reg_mod.M1Align.decode(m1_nonempty_wire)[0].items == [42]

        # Vector 2: Pad64 (reserved 40, align 64, qnorm8<-1e18, 1.0>, reserved 64 - F-03 & F-16.1 regression)
        pad64_wire = reg_mod.Pad64(head=5, tail=0xAB, qn_extreme=1.0).encode()
        assert len(pad64_wire) == 18  # 3 + 40 + 21 + 8 + 8 + 64 = 144 bits = 18 bytes
        assert reg_mod.Pad64.decode(pad64_wire)[0] == reg_mod.Pad64(head=5, tail=0xAB, qn_extreme=1.0)

        # Corrupted high bits (>32) in reserved 40, align 64, and reserved 64
        bad_pad_res40 = bytearray(pad64_wire)
        bad_pad_res40[38 // 8] |= 1 << (38 % 8)  # bit 38 is bit 35 of reserved 40 (>32)
        bad_pad_aln64 = bytearray(pad64_wire)
        bad_pad_aln64[60 // 8] |= 1 << (60 % 8)  # bit 60 is inside align 64 padding
        bad_pad_res64 = bytearray(pad64_wire)
        bad_pad_res64[138 // 8] |= 1 << (138 % 8)  # bit 138 is bit 58 of reserved 64 (>32)
        for bp in (bad_pad_res40, bad_pad_aln64, bad_pad_res64):
            try:
                reg_mod.Pad64.decode(bytes(bp))
                raise AssertionError("Expected INVALID_PADDING")
            except reg_mod.BistroCodecError as exc:
                assert exc.code == reg_mod.BistroErrorCode.INVALID_PADDING

        # Vector 3: RegPacket edge cases (F-01, F-02, F-06..F-08, F-13..F-15, F-18)
        # Note: cu8=-5 and scu8=-5 in Python clamp to 0 and must zero-suppress identically to cu8=0, scu8=0!
        rp_edge = reg_mod.RegPacket(
            fx_pos=1.3,
            fx_neg=-0.1,
            fx_zero=0.0,
            qn_asym=1.0,
            str_short="a€",    # 'a' (1B) + '€' (3B) = 4B
            u31=0x7FFFFFFF,
            e31=reg_mod.Eu31.TOP,
            es32=reg_mod.Es32.BIG_NEG,
            f32=reg_mod.F32.B0 | reg_mod.F32.B31,
            f40=reg_mod.F40.B0 | reg_mod.F40.B31 | reg_mod.F40.B39,
            f64=reg_mod.F64.B0 | reg_mod.F64.B63,
            cu8=-5,
            scu8=-5,
            i64_full=-9223372036854775808,
            u64_full=18446744073709551615,
            cu=reg_mod.ComplexUnion.make_opt_u16(0xBEEF),
        )
        rp_edge_wire = rp_edge.encode()
        rp_edge_zero_equiv = reg_mod.RegPacket(
            fx_pos=0.5,       # below min -> clamps to 1.3 (q=0)
            fx_neg=-1.0,      # below min -> clamps to -0.1 (q=0)
            fx_zero=0.0,
            qn_asym=1.0,
            str_short="a€",
            u31=0x7FFFFFFF,
            e31=reg_mod.Eu31.TOP,
            es32=reg_mod.Es32.BIG_NEG,
            f32=reg_mod.F32.B0 | reg_mod.F32.B31,
            f40=reg_mod.F40.B0 | reg_mod.F40.B31 | reg_mod.F40.B39,
            f64=reg_mod.F64.B0 | reg_mod.F64.B63,
            cu8=0,
            scu8=0,
            i64_full=-9223372036854775808,
            u64_full=18446744073709551615,
            cu=reg_mod.ComplexUnion.make_opt_u16(0xBEEF),
        )
        assert rp_edge_wire == rp_edge_zero_equiv.encode(), "Post-clamp zero suppression mismatch in Python"
        rp_dec, rp_n = reg_mod.RegPacket.decode(rp_edge_wire)
        assert rp_n == len(rp_edge_wire)
        assert rp_dec.fx_zero == 0.0 and rp_dec.qn_asym == 1.0
        assert rp_dec.str_short == "a€"
        assert rp_dec.cu8 == 0 and rp_dec.scu8 == 0
        assert rp_dec.i64_full == -9223372036854775808 and rp_dec.u64_full == 18446744073709551615

        # "a€z" is 5 UTF-8 bytes -> MUST fail string[..4] (byte capacity 4)
        try:
            reg_mod.RegPacket(
                fx_pos=1.3, fx_neg=-0.1, str_short="a€z",
                i64_full=0, u64_full=0,
            ).encode()
            raise AssertionError("Expected OUT_OF_RANGE for 5-byte UTF-8 'a€z' in string[..4]")
        except reg_mod.BistroCodecError as exc:
            assert exc.code == reg_mod.BistroErrorCode.OUT_OF_RANGE

        # Vector 4: 4-byte emoji UTF-8 string + nested union variant
        rp_emoji = reg_mod.RegPacket(
            fx_pos=1.4,
            fx_neg=-0.095,
            fx_zero=-0.3,
            qn_asym=0.0,
            str_short="😀",
            u31=0,
            e31=reg_mod.Eu31.ZERO,
            es32=reg_mod.Es32.ZERO,
            f32=reg_mod.F32(0),
            f40=reg_mod.F40(0),
            f64=reg_mod.F64(0),
            cu8=200,
            scu8=0,
            i64_full=9223372036854775807,
            u64_full=0,
            cu=reg_mod.ComplexUnion.make_nested(reg_mod.InnerUnion.make_byte_val(77)),
        )
        rp_emoji_wire = rp_emoji.encode()
        rp_emoji_dec, _ = reg_mod.RegPacket.decode(rp_emoji_wire)
        assert rp_emoji_dec.str_short == "😀"

        # Compile & run C++23 at -O2 against all regression vectors + BigRam (>4095B sizeof)
        reg_cpp_src = tmp / "check_reg.cpp"
        reg_cpp_exe = tmp / "check_reg"
        reg_cpp_src.write_text(f'''\
#include <array>
#include <limits>
#include <span>
#include "regressions.bistro.hpp"
#include "large_host.bistro.hpp"

int main()
{{
	using namespace reg::test;

	static_assert( sizeof( large::host::BigRam ) == 6096 );
	{{
		large::host::BigRam big{{}};
		big.a.fill( 1000000000000LL );
		big.b.fill( 1000000000001LL );
		big.c.fill( 1000000000000LL );
		big.a[0] = 1000000000001LL;
		big.c[253] = 1000000000001LL;
		std::array<uint8_t, bistro::traits<large::host::BigRam>::max_bytes> lwire{{}};
		const auto lw = bistro::encode( big, lwire );
		if ( !lw ) return 10;
		large::host::BigRam lrx{{}};
		const auto lr = bistro::decode( std::span<const uint8_t>( lwire.data(), *lw ), lrx );
		if ( !lr || *lr != *lw || !( lrx == big ) ) return 11;
	}}

	// M1Align empty & non-empty
	{{
		constexpr std::array<uint8_t, {len(m1_empty_wire)}> exp0{{ {hex_array(m1_empty_wire)} }};
		constexpr std::array<uint8_t, {len(m1_nonempty_wire)}> exp1{{ {hex_array(m1_nonempty_wire)} }};
		std::array<uint8_t, 16> buf{{}};
		M1Align m0{{}};
		auto w0 = bistro::encode( m0, buf );
		if ( !w0 || *w0 != exp0.size() || !std::equal( exp0.begin(), exp0.end(), buf.begin() ) ) return 12;
		M1Align m1{{}};
		static_cast<void>( m1.items.push_back( 42 ) );
		auto w1 = bistro::encode( m1, buf );
		if ( !w1 || *w1 != exp1.size() || !std::equal( exp1.begin(), exp1.end(), buf.begin() ) ) return 13;
	}}

	// Pad64 (>32-bit reserved & align 64 at -O2)
	{{
		constexpr std::array<uint8_t, {len(pad64_wire)}> exp{{ {hex_array(pad64_wire)} }};
		std::array<uint8_t, 32> buf{{}};
		Pad64 p{{ .head = 5, .tail = 0xABu, .qn_extreme = 1.0f }};
		auto w = bistro::encode( p, buf );
		if ( !w || *w != exp.size() || !std::equal( exp.begin(), exp.end(), buf.begin() ) ) return 14;
		Pad64 rx{{}};
		auto r = bistro::decode( exp, rx );
		if ( !r || *r != exp.size() || !( rx == p ) || rx.qn_extreme != 1.0f ) return 15;

		constexpr std::array<uint8_t, {len(bad_pad_res40)}> b1{{ {hex_array(bytes(bad_pad_res40))} }};
		constexpr std::array<uint8_t, {len(bad_pad_aln64)}> b2{{ {hex_array(bytes(bad_pad_aln64))} }};
		constexpr std::array<uint8_t, {len(bad_pad_res64)}> b3{{ {hex_array(bytes(bad_pad_res64))} }};
		if ( bistro::decode( b1, rx ).error() != bistro::error::INVALID_PADDING ) return 16;
		if ( bistro::decode( b2, rx ).error() != bistro::error::INVALID_PADDING ) return 17;
		if ( bistro::decode( b3, rx ).error() != bistro::error::INVALID_PADDING ) return 18;
	}}

	// RegPacket edge & emoji vectors
	{{
		constexpr std::array<uint8_t, {len(rp_edge_wire)}> exp_edge{{ {hex_array(rp_edge_wire)} }};
		RegPacket tx{{}};
		tx.fx_pos = 1.3f;
		tx.fx_neg = -0.1f;
		tx.fx_zero = 0.0f;
		tx.qn_asym = 1.0f;
		if ( !tx.str_short.assign_truncated( "a\\xE2\\x82\\xACz" ) ) return 20;
		tx.u31 = 0x7FFFFFFFu;
		tx.e31 = Eu31::TOP;
		tx.es32 = Es32::BIG_NEG;
		tx.f32 = F32::B0 | F32::B31;
		tx.f40 = F40::B0 | F40::B31 | F40::B39;
		tx.f64 = F64::B0 | F64::B63;
		tx.cu8 = 0;
		tx.scu8 = 0;
		tx.i64_full = std::numeric_limits<int64_t>::min();
		tx.u64_full = std::numeric_limits<uint64_t>::max();
		tx.cu = ComplexUnion::make_opt_u16( bistro::optional<uint16_t>{{ uint16_t{{ 0xBEEFu }} }} );

		std::array<uint8_t, bistro::traits<RegPacket>::max_bytes> wire{{}};
		auto w = bistro::encode( tx, wire );
		if ( !w || *w != exp_edge.size() || !std::equal( exp_edge.begin(), exp_edge.end(), wire.begin() ) ) return 21;
		RegPacket rx{{}};
		auto r = bistro::decode( exp_edge, rx );
		if ( !r || *r != exp_edge.size() || rx.fx_zero != 0.0f || rx.qn_asym != 1.0f ) return 22;
		if ( rx.str_short.view() != "a\\xE2\\x82\\xAC" ) return 23;

		constexpr std::array<uint8_t, {len(rp_emoji_wire)}> exp_emoji{{ {hex_array(rp_emoji_wire)} }};
		RegPacket tx2{{}};
		tx2.fx_pos = 1.4f;
		tx2.fx_neg = -0.095f;
		tx2.fx_zero = -0.3f;
		tx2.qn_asym = 0.0f;
		if ( !tx2.str_short.assign_truncated( "\\xF0\\x9F\\x98\\x80" "a" ) ) return 25;
		tx2.cu8 = 200u;
		tx2.i64_full = std::numeric_limits<int64_t>::max();
		tx2.cu = ComplexUnion::make_nested( InnerUnion::make_byte_val( 77u ) );
		auto w2 = bistro::encode( tx2, wire );
		if ( !w2 || *w2 != exp_emoji.size() || !std::equal( exp_emoji.begin(), exp_emoji.end(), wire.begin() ) ) return 26;
	}}

	return 0;
}}
''', encoding="utf-8")
        subprocess.run(
            [args.cxx, "-std=c++23", "-O2", "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra", "-Werror",
             f"-I{repo / 'src'}", f"-I{reg_cpp}", f"-I{large_cpp}", str(reg_cpp_src), "-o", str(reg_cpp_exe)],
            check=True,
        )
        subprocess.run([str(reg_cpp_exe)], check=True)

        if args.dotnet:
            cs_reg_dir = tmp / "cs_reg_proj"
            cs_reg_dir.mkdir(parents=True, exist_ok=True)
            for g in reg_cs.glob("*.cs"):
                shutil.copy2(g, cs_reg_dir / g.name)
            (cs_reg_dir / "CsReg.csproj").write_text(f'''\
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <BistroTargetFramework>{tfm}</BistroTargetFramework>
    <TargetFramework>$(BistroTargetFramework)</TargetFramework>
    <LangVersion>12</LangVersion>
    <Nullable>enable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="{repo / 'src' / 'Bistro.NET' / 'Bistro.NET.csproj'}" />
  </ItemGroup>
</Project>
''', encoding="utf-8")
            (cs_reg_dir / "Program.cs").write_text(f'''\
using System;
using Bistro;
using Reg.Test;

internal static class Program
{{
    static int Main()
    {{
        Span<byte> buf = stackalloc byte[256];

        // M1Align empty & non-empty
        ReadOnlySpan<byte> expM0 = new byte[] {{ {hex_array_cs(m1_empty_wire)} }};
        ReadOnlySpan<byte> expM1 = new byte[] {{ {hex_array_cs(m1_nonempty_wire)} }};
        var m0 = default(M1Align);
        if (m0.Encode(buf, out int n) != BistroError.Ok || !buf[..n].SequenceEqual(expM0)) return 1;
        var m1 = default(M1Align);
        m1.Items.TryAdd(42);
        if (m1.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expM1)) return 2;
        if (M1Align.Decode(expM1, out var m1Dec, out int nr) != BistroError.Ok || nr != expM1.Length || m1Dec.Items.Count != 1 || m1Dec.Items[0] != 42) return 3;

        // Pad64
        ReadOnlySpan<byte> expPad = new byte[] {{ {hex_array_cs(pad64_wire)} }};
        var p = new Pad64 {{ Head = 5, Tail = 0xAB, QnExtreme = 1.0f }};
        if (p.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expPad)) return 4;
        if (Pad64.Decode(expPad, out var pDec, out int pr) != BistroError.Ok || pr != expPad.Length || pDec.QnExtreme != 1.0f) return 40;
        if (Pad64.Decode(new byte[] {{ {hex_array_cs(bytes(bad_pad_res40))} }}, out _, out _) != BistroError.InvalidPadding) return 5;
        if (Pad64.Decode(new byte[] {{ {hex_array_cs(bytes(bad_pad_aln64))} }}, out _, out _) != BistroError.InvalidPadding) return 6;
        if (Pad64.Decode(new byte[] {{ {hex_array_cs(bytes(bad_pad_res64))} }}, out _, out _) != BistroError.InvalidPadding) return 7;

        // RegPacket edge vector (includes union with optional, long.MinValue, UTF-8 string)
        ReadOnlySpan<byte> expEdge = new byte[] {{ {hex_array_cs(rp_edge_wire)} }};
        var tx = new RegPacket
        {{
            FxPos = 1.3f,
            FxNeg = -0.1f,
            FxZero = 0.0f,
            QnAsym = 1.0f,
            U31 = 0x7FFFFFFFu,
            E31 = Eu31.Top,
            Es32 = Es32.BigNeg,
            F32 = F32.B0 | F32.B31,
            F40 = F40.B0 | F40.B31 | F40.B39,
            F64 = F64.B0 | F64.B63,
            Cu8 = 0,
            Scu8 = 0,
            I64Full = long.MinValue,
            U64Full = ulong.MaxValue,
            Cu = ComplexUnion.FromOptU16(0xBEEF),
        }};
        if (!tx.StrShort.TrySetTruncated("a€z")) return 9;
        if (tx.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expEdge)) return 10;
        if (RegPacket.Decode(expEdge, out var rx, out nr) != BistroError.Ok || nr != expEdge.Length) return 11;
        if (rx.FxZero != 0.0f || rx.QnAsym != 1.0f || rx.StrShort.ToString() != "a€") return 12;
        if (rx.I64Full != long.MinValue || rx.U64Full != ulong.MaxValue || rx.Cu.Kind != ComplexUnion.Tag.OptU16 || rx.Cu.OptU16 != 0xBEEF) return 13;

        // Emoji vector + nested union
        ReadOnlySpan<byte> expEmoji = new byte[] {{ {hex_array_cs(rp_emoji_wire)} }};
        var tx2 = new RegPacket
        {{
            FxPos = 1.4f,
            FxNeg = -0.095f,
            FxZero = -0.3f,
            QnAsym = 0.0f,
            Cu8 = 200,
            I64Full = long.MaxValue,
            U64Full = 0,
            Cu = ComplexUnion.FromNested(InnerUnion.FromByteVal(77)),
        }};
        if (!tx2.StrShort.TrySetTruncated("😀a")) return 15;
        if (tx2.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expEmoji)) return 16;

        return 0;
    }}
}}
''', encoding="utf-8")
            build_cmd = [
                args.dotnet, "build", str(cs_reg_dir / "CsReg.csproj"),
                "-c", "Release",
                f"-p:BistroTargetFramework={tfm}",
                "-p:UseAppHost=false",
                "-p:NuGetAudit=false",
                f"-p:CustomAfterMicrosoftCommonTargets={offline_targets}",
            ]
            packs_dir = Path("/usr/share/dotnet/packs")
            if packs_dir.is_dir():
                build_cmd.append(f"-p:RestoreSources={packs_dir}")
            subprocess.run(build_cmd, check=True, env=env)
            subprocess.run(
                [args.dotnet, str(cs_reg_dir / "bin" / "Release" / tfm / "CsReg.dll")],
                check=True,
                env=env,
            )

        if args.node:
            (reg_js / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            js_reg_test = reg_js / "check_reg.mjs"
            js_reg_test.write_text(f'''\
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {{
  Eu31, Es32, F32, F40, F64, InnerUnion, ComplexUnion, M1Align, Pad64, RegPacket,
  BistroCodecError, BistroErrorCode,
}} from "./regressions.bistro.js";

// 1. Generated JS ESM tests (F-01, F-02, F-08, F-13, F-14, F-15, F-16)
assert.equal(typeof F32.B31, "bigint");
assert.equal(typeof F40.B39, "bigint");
assert.equal(typeof F64.B63, "bigint");

const expM0 = [{hex_array_js(m1_empty_wire)}];
const expM1 = [{hex_array_js(m1_nonempty_wire)}];
assert.deepEqual([...new M1Align({{ items: [] }}).encode()], expM0);
assert.deepEqual([...new M1Align({{ items: [42] }}).encode()], expM1);
assert.deepEqual(M1Align.decode(new Uint8Array(expM1)).value.items, [42]);

const expPad = [{hex_array_js(pad64_wire)}];
assert.deepEqual([...new Pad64({{ head: 5, tail: 0xAB, qn_extreme: 1.0 }}).encode()], expPad);
assert.equal(Pad64.decode(new Uint8Array(expPad)).value.qn_extreme, 1.0);
for (const bad of [
  [{hex_array_js(bytes(bad_pad_res40))}],
  [{hex_array_js(bytes(bad_pad_aln64))}],
  [{hex_array_js(bytes(bad_pad_res64))}],
]) {{
  assert.throws(
    () => Pad64.decode(new Uint8Array(bad)),
    (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.INVALID_PADDING,
  );
}}

const expEdge = [{hex_array_js(rp_edge_wire)}];
const rpTx = new RegPacket({{
  fx_pos: 0.5,
  fx_neg: -1.0,
  fx_zero: 0.0,
  qn_asym: 1.0,
  str_short: "a€",
  u31: 0x7FFFFFFF,
  e31: Eu31.TOP,
  es32: Es32.BIG_NEG,
  f32: F32.B0 | F32.B31,
  f40: F40.B0 | F40.B31 | F40.B39,
  f64: F64.B0 | F64.B63,
  cu8: -5,
  scu8: -5,
  i64_full: -9223372036854775808n,
  u64_full: 18446744073709551615n,
  cu: ComplexUnion.make_opt_u16(0xBEEF),
}});
assert.deepEqual([...rpTx.encode()], expEdge);
const {{ value: rpRx }} = RegPacket.decode(new Uint8Array(expEdge));
assert.equal(rpRx.fx_zero, 0);
assert.equal(rpRx.qn_asym, 1);
assert.equal(rpRx.str_short, "a€");
assert.equal(rpRx.cu8, 0);
assert.equal(rpRx.scu8, 0);
assert.equal(rpRx.f40, F40.B0 | F40.B31 | F40.B39);

// 5-byte UTF-8 "a€z" in string[..4] & lone UTF-16 surrogate in string[..4] must fail
assert.throws(
  () => new RegPacket({{ ...rpTx, str_short: "a€z" }}).encode(),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.OUT_OF_RANGE,
);
assert.throws(
  () => new RegPacket({{ ...rpTx, str_short: "a\\uD800" }}).encode(),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.OUT_OF_RANGE,
);

const expEmoji = [{hex_array_js(rp_emoji_wire)}];
const rpEmoji = new RegPacket({{
  fx_pos: 1.4,
  fx_neg: -0.095,
  fx_zero: -0.3,
  qn_asym: 0.0,
  str_short: "😀",
  u31: 0,
  e31: Eu31.ZERO,
  es32: Es32.ZERO,
  f32: 0n,
  f40: 0n,
  f64: 0n,
  cu8: 200,
  scu8: 0,
  i64_full: 9223372036854775807n,
  u64_full: 0n,
  cu: ComplexUnion.make_nested(InnerUnion.make_byte_val(77)),
}});
assert.deepEqual([...rpEmoji.encode()], expEmoji);

// 2. Load tools/playground.html directly in Node vm and verify full engine + UI controller parity!
const html = fs.readFileSync({str(repo / 'tools' / 'playground.html')!r}, "utf8");
const scriptMatch = /<script>([\\s\\S]*?)<\\/script>/.exec(html);
assert.ok(scriptMatch, "Failed to extract <script> from playground.html");

function makeDummyEl() {{
  return {{
    value: "",
    textContent: "",
    innerHTML: "",
    title: "",
    disabled: false,
    scrollTop: 0,
    scrollLeft: 0,
    dataset: {{}},
    style: {{ setProperty() {{}} }},
    classList: {{ add() {{}}, remove() {{}}, toggle() {{}} }},
    addEventListener() {{}},
    appendChild() {{}},
    append() {{}},
    querySelectorAll() {{ return []; }},
    closest() {{ return null; }},
    get firstElementChild() {{
      if (!this._fc) this._fc = {{ innerHTML: "" }};
      return this._fc;
    }},
  }};
}}
const elCache = new Map();
const ctx = vm.createContext({{
  console,
  TextEncoder,
  TextDecoder,
  Uint8Array,
  ArrayBuffer,
  DataView,
  BigInt,
  Math,
  Number,
  String,
  Boolean,
  Object,
  Array,
  Map,
  Set,
  Error,
  SyntaxError,
  TypeError,
  RangeError,
  RegExp,
  JSON,
  parseInt,
  setTimeout: () => 0,
  clearTimeout: () => {{}},
  navigator: {{ clipboard: {{ writeText() {{}} }} }},
  window: {{ addEventListener() {{}}, matchMedia: () => ({{ matches: false }}) }},
  document: {{
    documentElement: {{ setAttribute() {{}} }},
    body: {{ style: {{}} }},
    getElementById(id) {{
      if (!elCache.has(id)) elCache.set(id, makeDummyEl());
      return elCache.get(id);
    }},
    createElement() {{ return makeDummyEl(); }},
    querySelectorAll() {{ return []; }},
  }},
}});
vm.runInContext(
  scriptMatch[1] + "\\nglobalThis.__pg = {{ compileBistroSchema, serializeAnnotated, decodeAnnotated, toBigIntExact, BistroCompileError, state, els, compileAndRun, loadPreset }};",
  ctx,
);
const pg = ctx.__pg;

// Verify all built-in presets compile & render without error
for (const preset of ["sensor", "device", "varints", "interop"]) {{
  pg.loadPreset(preset);
  assert.equal(pg.els.schemaError.textContent, "", `preset ${{preset}} schema error`);
  assert.equal(pg.els.payloadError.textContent, "", `preset ${{preset}} payload error`);
}}

// F-16.5: Huge exponent must reject immediately without freezing
const t0 = Date.now();
assert.throws(
  () => pg.compileBistroSchema('syntax = "bistro1"; package p; struct S {{ fixed<0, 1e9999999, 1> x; }}'),
  (e) => e.message.includes("exponent"),
);
assert.ok(Date.now() - t0 < 500, "Huge exponent took too long");

// F-16.4: Unsafe integer > MAX_SAFE_INTEGER rejected in toBigIntExact
assert.throws(
  () => pg.toBigIntExact(Number.MAX_SAFE_INTEGER + 1, "u64"),
  (e) => e.message.startsWith("OutOfRange:"),
);

// Compile regressions.bistro in Playground and verify wire bytes & decodeAnnotated parity!
const pgUnit = pg.compileBistroSchema({reg_schema_text!r});
const pgM1 = pgUnit.types.get("reg.test.M1Align");
const pgPad = pgUnit.types.get("reg.test.Pad64");
const pgReg = pgUnit.types.get("reg.test.RegPacket");

// F-09: M == 1 + align empty & non-empty in Playground
const pgM0Enc = pg.serializeAnnotated(pgM1, {{ items: [] }});
assert.deepEqual([...pgM0Enc.wireBytes], expM0);
const pgM1Enc = pg.serializeAnnotated(pgM1, {{ items: [42] }});
assert.deepEqual([...pgM1Enc.wireBytes], expM1);
assert.deepEqual([...pg.decodeAnnotated(pgM1, pgM1Enc.wireBytes).decodedValue.items], [42]);

// F-03 & F-16.1: Pad64 in Playground
const pgPadEnc = pg.serializeAnnotated(pgPad, {{ head: 5, tail: 0xAB, qn_extreme: 1.0 }});
assert.deepEqual([...pgPadEnc.wireBytes], expPad);
assert.equal(pg.decodeAnnotated(pgPad, pgPadEnc.wireBytes).decodedValue.qn_extreme, 1.0);

// F-01, F-02, F-14, F-15, F-16: RegPacket in Playground
const pgEdgeEnc = pg.serializeAnnotated(pgReg, {{
  fx_pos: 0.5,
  fx_neg: -1.0,
  fx_zero: 0.0,
  qn_asym: 1.0,
  str_short: "a€",
  u31: 0x7FFFFFFF,
  e31: "TOP",
  es32: "BIG_NEG",
  f32: (1n << 0n) | (1n << 31n),
  f40: (1n << 0n) | (1n << 31n) | (1n << 39n),
  f64: (1n << 0n) | (1n << 63n),
  cu8: -5,
  scu8: -5,
  i64_full: -9223372036854775808n,
  u64_full: 18446744073709551615n,
  cu: {{ opt_u16: 0xBEEF }},
}});
assert.deepEqual([...pgEdgeEnc.wireBytes], expEdge);
const pgEdgeDec = pg.decodeAnnotated(pgReg, pgEdgeEnc.wireBytes).decodedValue;
assert.equal(pgEdgeDec.fx_zero, 0);
assert.equal(pgEdgeDec.qn_asym, 1);
assert.equal(pgEdgeDec.str_short, "a€");
assert.equal(pgEdgeDec.f40, (1n << 0n) | (1n << 31n) | (1n << 39n));

// F-16.2 & F-16.3: Flags invalid bit throws OutOfRange; lone surrogate throws OutOfRange
const pgFlagsSchema = pg.compileBistroSchema('syntax = "bistro1"; package p; flags F : uint8 {{ A = 0; }} struct S {{ F f; }}');
assert.throws(
  () => pg.decodeAnnotated(pgFlagsSchema.types.get("p.S"), new Uint8Array([0x02])),
  (e) => e.message.startsWith("OutOfRange:"),
);
assert.throws(
  () => pg.serializeAnnotated(pgReg, {{ str_short: "a\\uD800" }}),
  (e) => e.message.startsWith("OutOfRange:"),
);

// F-24: Playground UI JS evaluator ("return" inside string literal, flags-first schema, JS keyword const/decl)
pg.els.schemaInput.value = 'syntax = "bistro1"; package p; const default = 7; flags F : ubits40 {{ B0 = 0; B39 = 39; }} struct Note {{ F f; string note[..20]; }}';
pg.state.jsByType.clear();
pg.state.rootTypeName = "Note";
pg.els.jsInput.value = '{{ f: F.B0 | F.B39, note: "please return" }}';
pg.compileAndRun();
assert.equal(pg.els.schemaError.textContent, "");
assert.equal(pg.els.payloadError.textContent, "");
assert.equal(
  pg.decodeAnnotated(pg.state.activeDecl, pg.state.result.wireBytes).decodedValue.note,
  "please return",
);
''', encoding="utf-8")
            subprocess.run([args.node, str(js_reg_test)], check=True)

        # -------------------------------------------------------------------
        # Parenthesized element-type & element-level optional array matrix
        # (Python, C++23, C#, JS ESM, and Playground)
        # -------------------------------------------------------------------
        elem_opt_bad_cases = [
            (
                "dup_flat_opt",
                'syntax = "bistro1"; package p; struct S { optional optional ubits7 foo[..8]; }',
                "optional (optional T)",
            ),
            (
                "dup_flat_opt_sparse",
                'syntax = "bistro1"; package p; struct S { optional optional sparse ubits7 foo[..8]; }',
                "optional (optional T)",
            ),
            (
                "outer_sparse_before_paren",
                'syntax = "bistro1"; package p; struct S { optional sparse (optional ubits7) foo[..8]; }',
                "'sparse' is an element modifier",
            ),
            (
                "outer_clamped_before_paren",
                'syntax = "bistro1"; package p; struct S { clamped (ubits7) foo[..8]; }',
                "'clamped' is an element modifier",
            ),
            (
                "dup_inner_opt",
                'syntax = "bistro1"; package p; struct S { (optional optional ubits7) foo[..8]; }',
                "Duplicate element modifier",
            ),
            (
                "paren_scalar_no_array",
                'syntax = "bistro1"; package p; struct S { (optional ubits7) scalar; }',
                "requires an array bound",
            ),
            (
                "paren_on_string",
                'syntax = "bistro1"; package p; struct S { (optional string) s[..8]; }',
                "not allowed on",
            ),
            (
                "paren_on_bytes",
                'syntax = "bistro1"; package p; struct S { (optional bytes) b[..8]; }',
                "not allowed on",
            ),
            (
                "union_elem_sparse",
                'syntax = "bistro1"; package p; union U { (optional sparse ubits7) v[..4]; }',
                "'sparse' modifier is not allowed on union variants",
            ),
        ]
        for label, bad_src, needle in elem_opt_bad_cases:
            expect_compile_error(label, bad_src, needle)

        # Verify SchemaHash equivalence for flat vs parenthesized sparse/clamped & distinctness for elem_optional
        sh_flat = tmp / "sh_flat.bistro"
        sh_paren_same = tmp / "sh_paren_same.bistro"
        sh_elem_opt = tmp / "sh_elem_opt.bistro"
        sh_both_opt = tmp / "sh_both_opt.bistro"
        sh_both_opt_sparse = tmp / "sh_both_opt_sparse.bistro"
        sh_flat_src = 'syntax = "bistro1"; package sh.test; struct S { optional sparse clamped ubits7 a[..8]; }\n'
        sh_paren_same_src = 'syntax = "bistro1"; package sh.test; struct S { optional (sparse clamped ubits7) a[..8]; }\n'
        sh_elem_opt_src = 'syntax = "bistro1"; package sh.test; struct S { (optional clamped ubits7) a[..8]; }\n'
        sh_both_opt_src = 'syntax = "bistro1"; package sh.test; struct S { optional (optional clamped ubits7) a[..8]; }\n'
        sh_both_opt_sparse_src = 'syntax = "bistro1"; package sh.test; struct S { optional (optional sparse clamped ubits7) a[..8]; }\n'
        sh_flat.write_text(sh_flat_src, encoding="utf-8")
        sh_paren_same.write_text(sh_paren_same_src, encoding="utf-8")
        sh_elem_opt.write_text(sh_elem_opt_src, encoding="utf-8")
        sh_both_opt.write_text(sh_both_opt_src, encoding="utf-8")
        sh_both_opt_sparse.write_text(sh_both_opt_sparse_src, encoding="utf-8")

        h_flat = bistroc.compile_schema(sh_flat).schema_hash
        h_paren_same = bistroc.compile_schema(sh_paren_same).schema_hash
        h_elem_opt = bistroc.compile_schema(sh_elem_opt).schema_hash
        h_both_opt = bistroc.compile_schema(sh_both_opt).schema_hash
        h_both_opt_sparse = bistroc.compile_schema(sh_both_opt_sparse).schema_hash
        assert h_flat == h_paren_same
        assert len({h_flat, h_elem_opt, h_both_opt, h_both_opt_sparse}) == 4

        elem_opt_schema_text = '''\
syntax = "bistro1";
package elem.opt;

union NonZeroUnion {
  Ping;
  uint16 code;
}

struct SingleSparseOpt {
  (optional sparse ubits7) items[..8];
}

union ArrayVariantUnion {
  Idle;
  (optional ubits7) opt_elems[..4];
  optional (optional uint16) opt_arr_opt_elems[..4];
  (optional NonZeroUnion) fixed_opt_u[2];
}

message ElemOptPacket {
  (optional ubits7) b_opt[..8];
  (optional sparse ubits7) b_opt_sparse[..8];
  optional (optional ubits7) opt_b_opt[..8];
  optional (optional sparse clamped ubits7) full_combo[..4];
  (optional NonZeroUnion) fixed_opt_union[3];
  optional (optional double) opt_fixed_f64[2];
  (optional int<10, 20>) fixed_nonzero_int[2];
  ArrayVariantUnion avu;
}
'''
        eo_schema = tmp / "elem_opt.bistro"
        eo_schema.write_text(elem_opt_schema_text, encoding="utf-8")
        eo_cpp = tmp / "eo_cpp"
        eo_py = tmp / "eo_py"
        eo_cs = tmp / "eo_cs"
        eo_js = tmp / "eo_js"
        eo_args = [str(eo_schema), "--cpp-out", str(eo_cpp), "--python-out", str(eo_py)]
        if args.dotnet:
            eo_args += ["--csharp-out", str(eo_cs)]
        if args.node:
            eo_args += ["--js-out", str(eo_js)]
        assert bistroc.main(eo_args) == 0

        sys.path.insert(0, str(eo_py))
        import elem_opt_bistro as eo_mod

        # Exact bit-level check: SingleSparseOpt([None, 0, 42])
        # len=3 (4b: 0b0011) | None (1b: 0) | Some(0) (2b: 1,0) | Some(42) (9b: 1,1,0x2A) = 16 bits = [0xA3, 0x55]
        sso_wire = eo_mod.SingleSparseOpt(items=[None, 0, 42]).encode()
        assert sso_wire == bytes([0xA3, 0x55]), f"Expected [0xA3, 0x55], got {list(sso_wire)}"
        assert eo_mod.SingleSparseOpt.decode(sso_wire)[0].items == [None, 0, 42]

        # Vector A: all-zero ElemOptPacket (tests Mode 1 masking of fixed (optional NonZeroUnion)[3] & (optional int<10,20>)[2])
        eop_zero = eo_mod.ElemOptPacket()
        eop_zero_wire = eop_zero.encode()
        assert len(eop_zero_wire) == 2  # 1 (mode=1) + 4 (mask=0) + 3 (inline opt=0) + 2 (avu=Idle) = 10 bits = 2 bytes
        assert eo_mod.ElemOptPacket.decode(eop_zero_wire) == (eop_zero, 2)

        # Vector B: populated combo (None vs Some(0) vs Some(non-zero), outer Some([]) vs None, clamped+sparse+optional, 8B double alignment)
        eop_raw = eo_mod.ElemOptPacket(
            b_opt=[None, 0, 127],
            b_opt_sparse=[None, 0, 42],
            opt_b_opt=[],
            full_combo=[None, -5, 0, 200],  # clamps to [None, 0, 0, 127]
            fixed_opt_union=[None, eo_mod.NonZeroUnion.make_Ping(), eo_mod.NonZeroUnion.make_code(0x1234)],
            opt_fixed_f64=[None, 3.25],
            fixed_nonzero_int=[15, None],
            avu=eo_mod.ArrayVariantUnion.make_opt_arr_opt_elems([None, 500]),
        )
        eop_canon = eo_mod.ElemOptPacket(
            b_opt=[None, 0, 127],
            b_opt_sparse=[None, 0, 42],
            opt_b_opt=[],
            full_combo=[None, 0, 0, 127],
            fixed_opt_union=[None, eo_mod.NonZeroUnion.make_Ping(), eo_mod.NonZeroUnion.make_code(0x1234)],
            opt_fixed_f64=[None, 3.25],
            fixed_nonzero_int=[15, None],
            avu=eo_mod.ArrayVariantUnion.make_opt_arr_opt_elems([None, 500]),
        )
        eop_pop_wire = eop_raw.encode()
        assert eop_pop_wire == eop_canon.encode()
        assert eo_mod.ElemOptPacket.decode(eop_pop_wire) == (eop_canon, len(eop_pop_wire))

        # Vector C: Mode 1 sparse message where b_opt=[None] (non-empty bounded array of None -> len-1=0!) and avu=fixed_opt_u
        eop_sparse = eo_mod.ElemOptPacket(
            b_opt=[None],
            avu=eo_mod.ArrayVariantUnion.make_fixed_opt_u([eo_mod.NonZeroUnion.make_Ping(), None]),
        )
        eop_sparse_wire = eop_sparse.encode()
        assert eo_mod.ElemOptPacket.decode(eop_sparse_wire) == (eop_sparse, len(eop_sparse_wire))

        # C++23 verification at -O2 (including 8-byte aligned optional<array<optional<double>, 2>> stride & flag offset!)
        eo_cpp_src = tmp / "check_elem_opt.cpp"
        eo_cpp_exe = tmp / "check_elem_opt"
        eo_cpp_src.write_text(f'''\
#include <algorithm>
#include <array>
#include <optional>
#include <span>
#include "elem_opt.bistro.hpp"

int main()
{{
	using namespace elem::opt;
	static_assert( kSchemaHash == 0x{eo_mod.SCHEMA_HASH:08X}u );

	// 1. SingleSparseOpt([None, 0, 42]) == [0xA3, 0x55]
	{{
		constexpr std::array<uint8_t, 2> exp_sso{{ 0xA3u, 0x55u }};
		SingleSparseOpt tx{{}};
		static_cast<void>( tx.items.push_back( std::nullopt ) );
		static_cast<void>( tx.items.push_back( uint8_t{{ 0 }} ) );
		static_cast<void>( tx.items.push_back( uint8_t{{ 42 }} ) );
		std::array<uint8_t, bistro::traits<SingleSparseOpt>::max_bytes> wire{{}};
		const auto w = bistro::encode( tx, wire );
		if ( !w || *w != 2 || !std::equal( exp_sso.begin(), exp_sso.end(), wire.begin() ) ) return 1;
		SingleSparseOpt rx{{}};
		const auto r = bistro::decode( exp_sso, rx );
		if ( !r || *r != 2 || !( rx == tx ) ) return 2;
	}}

	// 2. Vector A: all-zero ElemOptPacket
	{{
		constexpr std::array<uint8_t, {len(eop_zero_wire)}> exp_zero{{ {hex_array(eop_zero_wire)} }};
		const ElemOptPacket tx{{}};
		std::array<uint8_t, bistro::traits<ElemOptPacket>::max_bytes> wire{{}};
		const auto w = bistro::encode( tx, wire );
		if ( !w || *w != exp_zero.size() || !std::equal( exp_zero.begin(), exp_zero.end(), wire.begin() ) ) return 3;
		ElemOptPacket rx{{}};
		rx.opt_b_opt.emplace(); // pre-dirty rx to prove decode clears non-zero state in Mode 1!
		rx.fixed_opt_union[1] = NonZeroUnion::make_Ping();
		rx.fixed_nonzero_int[0] = uint8_t{{ 17 }};
		const auto r = bistro::decode( exp_zero, rx );
		if ( !r || *r != exp_zero.size() || !( rx == tx ) ) return 4;
	}}

	// 3. Vector B: populated combo (including assign_truncated + clamped 200->127 + 8B aligned double)
	{{
		constexpr std::array<uint8_t, {len(eop_pop_wire)}> exp_pop{{ {hex_array(eop_pop_wire)} }};
		ElemOptPacket tx{{}};
		static_cast<void>( tx.b_opt.push_back( std::nullopt ) );
		static_cast<void>( tx.b_opt.push_back( uint8_t{{ 0 }} ) );
		static_cast<void>( tx.b_opt.push_back( uint8_t{{ 127 }} ) );
		static_cast<void>( tx.b_opt_sparse.push_back( std::nullopt ) );
		static_cast<void>( tx.b_opt_sparse.push_back( uint8_t{{ 0 }} ) );
		static_cast<void>( tx.b_opt_sparse.push_back( uint8_t{{ 42 }} ) );
		tx.opt_b_opt.emplace(); // Some(empty repeated)
		const std::array<bistro::optional<uint8_t>, 5> raw_combo{{
			std::nullopt, uint8_t{{ 0 }}, uint8_t{{ 0 }}, uint8_t{{ 200 }}, uint8_t{{ 99 }}
		}};
		tx.full_combo.emplace().assign_truncated( raw_combo );
		tx.fixed_opt_union[0] = std::nullopt;
		tx.fixed_opt_union[1] = NonZeroUnion::make_Ping();
		tx.fixed_opt_union[2] = NonZeroUnion::make_code( 0x1234u );
		tx.opt_fixed_f64 = std::array<bistro::optional<double>, 2>{{ std::nullopt, 3.25 }};
		tx.fixed_nonzero_int = {{ uint8_t{{ 15 }}, std::nullopt }};
		bistro::repeated<bistro::optional<uint16_t>, 4> u_items{{}};
		static_cast<void>( u_items.push_back( std::nullopt ) );
		static_cast<void>( u_items.push_back( uint16_t{{ 500 }} ) );
		tx.avu = ArrayVariantUnion::make_opt_arr_opt_elems( bistro::optional<bistro::repeated<bistro::optional<uint16_t>, 4>>{{ u_items }} );

		std::array<uint8_t, bistro::traits<ElemOptPacket>::max_bytes> wire{{}};
		const auto w = bistro::encode( tx, wire );
		if ( !w || *w != exp_pop.size() || !std::equal( exp_pop.begin(), exp_pop.end(), wire.begin() ) ) return 5;
		ElemOptPacket rx{{}};
		const auto r = bistro::decode( exp_pop, rx );
		if ( !r || *r != exp_pop.size() ) return 6;
		if ( !rx.full_combo || rx.full_combo->size() != 4 || ( *rx.full_combo )[0].has_value() || *( *rx.full_combo )[3] != 127u ) return 7;
		if ( !rx.opt_fixed_f64 || ( *rx.opt_fixed_f64 )[0].has_value() || *( *rx.opt_fixed_f64 )[1] != 3.25 ) return 8;
	}}

	// 4. Vector C: Mode 1 b_opt=[None] (len-1 = 0) + union fixed_opt_u
	{{
		constexpr std::array<uint8_t, {len(eop_sparse_wire)}> exp_sp{{ {hex_array(eop_sparse_wire)} }};
		ElemOptPacket tx{{}};
		static_cast<void>( tx.b_opt.push_back( std::nullopt ) );
		tx.avu = ArrayVariantUnion::make_fixed_opt_u( std::array<bistro::optional<NonZeroUnion>, 2>{{
			NonZeroUnion::make_Ping(), std::nullopt
		}} );
		std::array<uint8_t, bistro::traits<ElemOptPacket>::max_bytes> wire{{}};
		const auto w = bistro::encode( tx, wire );
		if ( !w || *w != exp_sp.size() || !std::equal( exp_sp.begin(), exp_sp.end(), wire.begin() ) ) return 9;
		ElemOptPacket rx{{}};
		const auto r = bistro::decode( exp_sp, rx );
		if ( !r || *r != exp_sp.size() || !( rx == tx ) ) return 10;
	}}

	return 0;
}}
''', encoding="utf-8")
        subprocess.run(
            [args.cxx, "-std=c++23", "-O2", "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra", "-Werror", "-Wsign-conversion",
             f"-I{repo / 'src'}", f"-I{eo_cpp}", str(eo_cpp_src), "-o", str(eo_cpp_exe)],
            check=True,
        )
        subprocess.run([str(eo_cpp_exe)], check=True)
        eo_cpp_san = tmp / "check_elem_opt_san"
        subprocess.run(
            [args.cxx, "-std=c++23", "-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
             "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra", "-Werror", "-Wsign-conversion",
             f"-I{repo / 'src'}", f"-I{eo_cpp}", str(eo_cpp_src), "-o", str(eo_cpp_san)],
            check=True,
        )
        subprocess.run([str(eo_cpp_san)], check=True)

        # C# verification (wire parity + overlapped union with Nullable/InlineArray + 0 heap allocations!)
        if args.dotnet:
            cs_eo_dir = tmp / "cs_eo_proj"
            cs_eo_dir.mkdir(parents=True, exist_ok=True)
            for g in eo_cs.glob("*.cs"):
                shutil.copy2(g, cs_eo_dir / g.name)
            (cs_eo_dir / "CsElemOpt.csproj").write_text(f'''\
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <BistroTargetFramework>{tfm}</BistroTargetFramework>
    <TargetFramework>$(BistroTargetFramework)</TargetFramework>
    <LangVersion>12</LangVersion>
    <Nullable>enable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="{repo / 'src' / 'Bistro.NET' / 'Bistro.NET.csproj'}" />
  </ItemGroup>
</Project>
''', encoding="utf-8")
            (cs_eo_dir / "Program.cs").write_text(f'''\
using System;
using Bistro;
using Elem.Opt;

internal static class Program
{{
    static int Main()
    {{
        uint sh = BistroSchema.SchemaHash;
        if (sh != 0x{eo_mod.SCHEMA_HASH:08X}u) return 1;
        Span<byte> buf = stackalloc byte[256];

        // 1. SingleSparseOpt([null, 0, 42]) == [0xA3, 0x55]
        ReadOnlySpan<byte> expSso = new byte[] {{ 0xA3, 0x55 }};
        var sso = default(SingleSparseOpt);
        sso.Items.TryAdd(null);
        sso.Items.TryAdd(0);
        sso.Items.TryAdd(42);
        if (sso.Encode(buf, out int n) != BistroError.Ok || !buf[..n].SequenceEqual(expSso)) return 2;
        if (SingleSparseOpt.Decode(expSso, out var ssoRx, out int nr) != BistroError.Ok || nr != 2 || ssoRx != sso) return 3;

        // 2. Vector A: all-zero ElemOptPacket
        ReadOnlySpan<byte> expZero = new byte[] {{ {hex_array_cs(eop_zero_wire)} }};
        var zeroTx = default(ElemOptPacket);
        if (zeroTx.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expZero)) return 4;
        if (ElemOptPacket.Decode(expZero, out var zeroRx, out nr) != BistroError.Ok || nr != expZero.Length || zeroRx != zeroTx) return 5;

        // 3. Vector B: populated combo
        ReadOnlySpan<byte> expPop = new byte[] {{ {hex_array_cs(eop_pop_wire)} }};
        var popTx = default(ElemOptPacket);
        popTx.BOpt.TrySet(new byte?[] {{ null, 0, 127 }});
        popTx.BOptSparse.TrySet(new byte?[] {{ null, 0, 42 }});
        popTx.OptBOpt = default(BistroRepeated<byte?, ElemOptPacket.OptBOptBuf>);
        var combo = default(BistroRepeated<byte?, ElemOptPacket.FullComboBuf>);
        combo.SetTruncated(new byte?[] {{ null, 0, 0, 200, 99 }});
        popTx.FullCombo = combo;
        popTx.FixedOptUnion[0] = null;
        popTx.FixedOptUnion[1] = NonZeroUnion.FromPing();
        popTx.FixedOptUnion[2] = NonZeroUnion.FromCode(0x1234);
        var f64Buf = default(ElemOptPacket.OptFixedF64Buf);
        f64Buf[0] = null;
        f64Buf[1] = 3.25;
        popTx.OptFixedF64 = f64Buf;
        popTx.FixedNonzeroInt[0] = 15;
        popTx.FixedNonzeroInt[1] = null;
        var avuArr = default(BistroRepeated<ushort?, ArrayVariantUnion.OptArrOptElemsBuf>);
        avuArr.TryAdd(null);
        avuArr.TryAdd(500);
        popTx.Avu = ArrayVariantUnion.FromOptArrOptElems(avuArr);

        if (popTx.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expPop)) return 6;
        if (ElemOptPacket.Decode(expPop, out var popRx, out nr) != BistroError.Ok || nr != expPop.Length) return 7;
        if (!popRx.FullCombo.HasValue || popRx.FullCombo.GetValueOrDefault().Count != 4 || popRx.FullCombo.GetValueOrDefault()[3] != 127) return 8;
        if (!popRx.OptFixedF64.HasValue || popRx.OptFixedF64.GetValueOrDefault()[0] != null || popRx.OptFixedF64.GetValueOrDefault()[1] != 3.25) return 9;

        // 4. Vector C + 0-heap-allocation check
        ReadOnlySpan<byte> expSp = new byte[] {{ {hex_array_cs(eop_sparse_wire)} }};
        var spTx = default(ElemOptPacket);
        spTx.BOpt.TryAdd(null);
        var fixedU = default(ArrayVariantUnion.FixedOptUBuf);
        fixedU[0] = NonZeroUnion.FromPing();
        fixedU[1] = null;
        spTx.Avu = ArrayVariantUnion.FromFixedOptU(fixedU);
        // Warmup JIT
        if (spTx.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expSp)) return 10;
        if (ElemOptPacket.Decode(expSp, out var spRx, out nr) != BistroError.Ok || nr != expSp.Length || spRx != spTx) return 11;

        long before = GC.GetAllocatedBytesForCurrentThread();
        for (int i = 0; i < 64; i++)
        {{
            if (spTx.Encode(buf, out n) != BistroError.Ok) return 12;
            if (ElemOptPacket.Decode(buf[..n], out spRx, out nr) != BistroError.Ok) return 13;
            if (spRx != spTx) return 14;
        }}
        long alloc = GC.GetAllocatedBytesForCurrentThread() - before;
        if (alloc != 0)
        {{
            Console.Error.WriteLine($"Unexpected heap allocation: {{alloc}} bytes");
            return 15;
        }}
        return 0;
    }}
}}
''', encoding="utf-8")
            eo_build_cmd = [
                args.dotnet, "build", str(cs_eo_dir / "CsElemOpt.csproj"),
                "-c", "Release",
                f"-p:BistroTargetFramework={tfm}",
                "-p:UseAppHost=false",
                "-p:NuGetAudit=false",
                f"-p:CustomAfterMicrosoftCommonTargets={offline_targets}",
            ]
            packs_dir = Path("/usr/share/dotnet/packs")
            if packs_dir.is_dir():
                eo_build_cmd.append(f"-p:RestoreSources={packs_dir}")
            subprocess.run(eo_build_cmd, check=True, env=env)
            subprocess.run(
                [args.dotnet, str(cs_eo_dir / "bin" / "Release" / tfm / "CsElemOpt.dll")],
                check=True,
                env=env,
            )

        # JS ESM + Playground verification for parenthesized element types & element-level optional arrays
        if args.node:
            (eo_js / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            js_eo_test = eo_js / "check_elem_opt.mjs"
            js_eo_test.write_text(f'''\
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {{
  SCHEMA_HASH, NonZeroUnion, SingleSparseOpt, ArrayVariantUnion, ElemOptPacket,
}} from "./elem_opt.bistro.js";

assert.equal(SCHEMA_HASH, 0x{eo_mod.SCHEMA_HASH:08X});

const expSso = [0xA3, 0x55];
assert.deepEqual([...new SingleSparseOpt({{ items: [null, 0, 42] }}).encode()], expSso);
assert.deepEqual(SingleSparseOpt.decode(new Uint8Array(expSso)).value.items, [null, 0, 42]);

const expZero = [{hex_array_js(eop_zero_wire)}];
const jsZero = new ElemOptPacket();
assert.deepEqual([...jsZero.encode()], expZero);
assert.deepEqual(ElemOptPacket.decode(new Uint8Array(expZero)).value, jsZero);

const expPop = [{hex_array_js(eop_pop_wire)}];
const jsPop = new ElemOptPacket({{
  b_opt: [null, 0, 127],
  b_opt_sparse: [null, 0, 42],
  opt_b_opt: [],
  full_combo: [null, -5, 0, 200],
  fixed_opt_union: [null, NonZeroUnion.make_Ping(), NonZeroUnion.make_code(0x1234)],
  opt_fixed_f64: [null, 3.25],
  fixed_nonzero_int: [15, null],
  avu: ArrayVariantUnion.make_opt_arr_opt_elems([null, 500]),
}});
assert.deepEqual([...jsPop.encode()], expPop);
const jsPopRx = ElemOptPacket.decode(new Uint8Array(expPop)).value;
assert.deepEqual(jsPopRx.full_combo, [null, 0, 0, 127]);
assert.deepEqual(jsPopRx.opt_fixed_f64, [null, 3.25]);
assert.deepEqual(jsPopRx.avu, ArrayVariantUnion.make_opt_arr_opt_elems([null, 500]));

const expSp = [{hex_array_js(eop_sparse_wire)}];
const jsSp = new ElemOptPacket({{
  b_opt: [null],
  avu: ArrayVariantUnion.make_fixed_opt_u([NonZeroUnion.make_Ping(), null]),
}});
assert.deepEqual([...jsSp.encode()], expSp);
assert.deepEqual(ElemOptPacket.decode(new Uint8Array(expSp)).value, jsSp);

// Playground compiler, SchemaHash, starter sample generator, serializer, and decoder verification
const html = fs.readFileSync({str(repo / 'tools' / 'playground.html')!r}, "utf8");
const scriptMatch = /<script>([\\s\\S]*?)<\\/script>/.exec(html);
assert.ok(scriptMatch);
function makeDummyEl() {{
  return {{
    value: "", textContent: "", innerHTML: "", title: "", disabled: false,
    scrollTop: 0, scrollLeft: 0, dataset: {{}}, style: {{ setProperty() {{}} }},
    classList: {{ add() {{}}, remove() {{}}, toggle() {{}} }},
    addEventListener() {{}}, appendChild() {{}}, append() {{}},
    querySelectorAll() {{ return []; }}, closest() {{ return null; }},
    get firstElementChild() {{ if (!this._fc) this._fc = {{ innerHTML: "" }}; return this._fc; }},
  }};
}}
const elCache = new Map();
const ctx = vm.createContext({{
  console, TextEncoder, TextDecoder, Uint8Array, ArrayBuffer, DataView, BigInt, Math,
  Number, String, Boolean, Object, Array, Map, Set, Error, SyntaxError, TypeError,
  RangeError, RegExp, JSON, parseInt, setTimeout: () => 0, clearTimeout: () => {{}},
  navigator: {{ clipboard: {{ writeText() {{}} }} }},
  window: {{ addEventListener() {{}}, matchMedia: () => ({{ matches: false }}) }},
  document: {{
    documentElement: {{ setAttribute() {{}} }}, body: {{ style: {{}} }},
    getElementById(id) {{ if (!elCache.has(id)) elCache.set(id, makeDummyEl()); return elCache.get(id); }},
    createElement() {{ return makeDummyEl(); }}, querySelectorAll() {{ return []; }},
  }},
}});
vm.runInContext(
  scriptMatch[1] + "\\nglobalThis.__pg = {{ compileBistroSchema, serializeAnnotated, decodeAnnotated, state, els, compileAndRun }};",
  ctx,
);
const pg = ctx.__pg;

// Negative compiler cases in Playground
const badCases = {[[src, needle] for _, src, needle in elem_opt_bad_cases]!r};
for (const [badSrc, needle] of badCases) {{
  assert.throws(
    () => pg.compileBistroSchema(badSrc),
    (e) => e.message.includes(needle),
    `Playground did not reject ${{badSrc}} with ${{needle}}`,
  );
}}

// SchemaHash parity between bistroc.py and Playground
assert.equal(pg.compileBistroSchema({sh_flat_src!r}).schemaHash, {h_flat});
assert.equal(pg.compileBistroSchema({sh_paren_same_src!r}).schemaHash, {h_paren_same});
assert.equal(pg.compileBistroSchema({sh_elem_opt_src!r}).schemaHash, {h_elem_opt});
assert.equal(pg.compileBistroSchema({sh_both_opt_src!r}).schemaHash, {h_both_opt});
assert.equal(pg.compileBistroSchema({sh_both_opt_sparse_src!r}).schemaHash, {h_both_opt_sparse});

const pgEo = pg.compileBistroSchema({elem_opt_schema_text!r});
assert.equal(pgEo.schemaHash, 0x{eo_mod.SCHEMA_HASH:08X});

const pgSso = pgEo.types.get("elem.opt.SingleSparseOpt");
const pgEop = pgEo.types.get("elem.opt.ElemOptPacket");
assert.deepEqual([...pg.serializeAnnotated(pgSso, {{ items: [null, 0, 42] }}).wireBytes], expSso);
assert.deepEqual(
  JSON.parse(JSON.stringify(pg.decodeAnnotated(pgSso, new Uint8Array(expSso)).decodedValue.items)),
  [null, 0, 42],
);

assert.deepEqual([...pg.serializeAnnotated(pgEop, {{}}).wireBytes], expZero);
const pgPopEnc = pg.serializeAnnotated(pgEop, {{
  b_opt: [null, 0, 127],
  b_opt_sparse: [null, 0, 42],
  opt_b_opt: [],
  full_combo: [null, -5, 0, 200],
  fixed_opt_union: [null, "Ping", {{ code: 0x1234 }}],
  opt_fixed_f64: [null, 3.25],
  fixed_nonzero_int: [15, null],
  avu: {{ opt_arr_opt_elems: [null, 500] }},
}});
assert.deepEqual([...pgPopEnc.wireBytes], expPop);
const pgPopDec = JSON.parse(JSON.stringify(pg.decodeAnnotated(pgEop, pgPopEnc.wireBytes).decodedValue));
assert.deepEqual(pgPopDec.full_combo, [null, 0, 0, 127]);
assert.deepEqual(pgPopDec.opt_fixed_f64, [null, 3.25]);
assert.deepEqual(pgPopDec.avu, {{ opt_arr_opt_elems: [null, 500] }});

// Verify Playground starter sample generator runs cleanly on ElemOptPacket
pg.els.schemaInput.value = {elem_opt_schema_text!r};
pg.state.jsByType.clear();
pg.state.rootTypeName = "";
pg.compileAndRun();
assert.equal(pg.els.schemaError.textContent, "");
assert.equal(pg.els.payloadError.textContent, "");
''', encoding="utf-8")
            subprocess.run([args.node, str(js_eo_test)], check=True)

        # =====================================================================
        # Wire constant directives (`bit`, `byte`) + `0b` binary literals
        # =====================================================================
        const_dir_bad_cases = [
            ("bit_gt_1", 'syntax = "bistro1"; package p; struct S { bit 2; }', "must be in 0..1"),
            ("bit_neg", 'syntax = "bistro1"; package p; struct S { bit -1; }', "must be in 0..1"),
            ("bit_const_range", 'syntax = "bistro1"; package p; const TWO = 2; struct S { bit TWO; }', "must be in 0..1"),
            ("byte_gt_255", 'syntax = "bistro1"; package p; struct S { byte 256; }', "must be in 0..255"),
            ("byte_neg", 'syntax = "bistro1"; package p; struct S { byte -1; }', "must be in 0..255"),
            ("byte_const_range", 'syntax = "bistro1"; package p; const BIG = 0x100; struct S { byte BIG; }', "must be in 0..255"),
            ("bin_bad_digit", 'syntax = "bistro1"; package p; const X = 0b102; struct S { uint8 a; }', "integer literal"),
            ("bin_empty", 'syntax = "bistro1"; package p; const X = 0b; struct S { uint8 a; }', "integer literal"),
            ("bin_in_qnorm", 'syntax = "bistro1"; package p; struct S { qnorm8<0b0, 1.0> x; }', "not allowed"),
            ("bin_in_fixed", 'syntax = "bistro1"; package p; struct S { fixed<0.0, 10.0, 0b1> x; }', "not allowed"),
            ("bit_empty", 'syntax = "bistro1"; package p; struct S { bit; }', "Expected"),
            ("byte_trailing_comma", 'syntax = "bistro1"; package p; struct S { byte 0xAA,; }', "Expected"),
            ("bit_in_union", 'syntax = "bistro1"; package p; union U { Idle; bit 1; }', "Expected"),
            ("field_named_bit", 'syntax = "bistro1"; package p; struct S { uint8 bit; }', "reserved keyword"),
            ("field_named_byte", 'syntax = "bistro1"; package p; struct S { uint8 byte; }', "reserved keyword"),
            (
                "sparse_nonzero_const_struct",
                'syntax = "bistro1"; package p; struct Hdr { bit 1; uint16 x; } struct Outer { sparse Hdr h; }',
                "must be zeroable",
            ),
        ]
        for label, bad_src, needle in const_dir_bad_cases:
            expect_compile_error(label, bad_src, needle)

        # Leading bit/byte in message with M >= 1 emits warning (and fails under --Werror), while struct is clean
        warn_msg_schema = tmp / "warn_leading_bit.bistro"
        warn_msg_schema.write_text(
            'syntax = "bistro1";\npackage warn.test;\nmessage DeviceMsg {\n  bit 1;\n  reserved 7;\n  uint16 cmd;\n}\n',
            encoding="utf-8",
        )
        proc_warn = subprocess.run(
            [sys.executable, str(repo / "tools" / "bistroc.py"), str(warn_msg_schema), "--print-info"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "follows the 1-bit message mode header" in proc_warn.stderr, proc_warn.stderr
        proc_werr = subprocess.run(
            [sys.executable, str(repo / "tools" / "bistroc.py"), str(warn_msg_schema), "--Werror"],
            capture_output=True,
            text=True,
        )
        assert proc_werr.returncode != 0

        clean_struct_schema = tmp / "clean_leading_bit.bistro"
        clean_struct_schema.write_text(
            'syntax = "bistro1";\npackage warn.test;\n'
            'struct DeviceStruct {\n  bit 1;\n  reserved 7;\n  uint16 cmd;\n}\n'
            'message MidBitMsg {\n  uint16 cmd;\n  bit 1;\n}\n',
            encoding="utf-8",
        )
        proc_clean = subprocess.run(
            [sys.executable, str(repo / "tools" / "bistroc.py"), str(clean_struct_schema), "--Werror"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert proc_clean.stderr == "", proc_clean.stderr

        # SchemaHash equivalence & distinctness for bit / byte / 0b
        def _hash_of(name: str, body: str) -> int:
            p = tmp / f"{name}.bistro"
            p.write_text(body, encoding="utf-8")
            return bistroc.compile_schema(p).schema_hash

        sh_bit_lit = 'syntax = "bistro1"; package h; struct S { bit 1, 0, 1; }'
        sh_bit_const = 'syntax = "bistro1"; package h; const ONE = 0b1; struct S { bit ONE, 0x0, 0b0_1; }'
        sh_byte_hex = 'syntax = "bistro1"; package h; struct S { byte 0xAA, 0b0101_0101; }'
        sh_byte_dec = 'syntax = "bistro1"; package h; const B = 85; struct S { byte 170, B; }'
        sh_bit8 = 'syntax = "bistro1"; package h; struct S { bit 1, 0, 0, 0, 0, 0, 0, 0; }'
        sh_byte1 = 'syntax = "bistro1"; package h; struct S { byte 0x01; }'
        h_bit_lit = _hash_of("sh_bit_lit", sh_bit_lit)
        h_bit_const = _hash_of("sh_bit_const", sh_bit_const)
        h_byte_hex = _hash_of("sh_byte_hex", sh_byte_hex)
        h_byte_dec = _hash_of("sh_byte_dec", sh_byte_dec)
        h_bit8 = _hash_of("sh_bit8", sh_bit8)
        h_byte1 = _hash_of("sh_byte1", sh_byte1)
        assert h_bit_lit == h_bit_const
        assert h_byte_hex == h_byte_dec
        assert h_bit8 != h_byte1

        const_dir_schema = tmp / "const_directives.bistro"
        const_dir_schema_text = '''\
syntax = "bistro1";
package interop.consts;

const BIT_HI = 0b1;
const SYNC_A = 0xAA;
const SYNC_B = 0b0101_0101;

struct ZeroableConsts {
  bit 0, 0;
  byte 0x00, 0b0000_0000;
  uint16 val;
}

struct NonZeroHeader {
  bit BIT_HI;
  reserved 7;
}

struct HighBitHeader {
  reserved 7;
  bit 1;
}

message CommandHeader {
  ubits6 seq;
  bool ack_required;
  uint8 opcode;
  uint16 arg;
}

struct DeviceCommand {
  bit 1;
  reserved 7;
  CommandHeader cmd;
}

message InteropPacket {
  ZeroableConsts zc;
  NonZeroHeader hdr;
  ubits3 tag;
  bit 1, 0, 1, 1, 0;
  byte SYNC_A, SYNC_B, 0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE;
  align 8;
  optional DeviceCommand sub;
  uint32 tail;
}
'''
        const_dir_schema.write_text(const_dir_schema_text, encoding="utf-8")
        cd_unit = bistroc.compile_schema(const_dir_schema)
        assert cd_unit.types["interop.consts.ZeroableConsts"].can_be_zero is True
        assert cd_unit.types["interop.consts.NonZeroHeader"].can_be_zero is False
        assert cd_unit.types["interop.consts.DeviceCommand"].can_be_zero is False
        assert cd_unit.types["interop.consts.InteropPacket"].can_be_zero is False
        # In InteropPacket: zc (zeroable, 26b), tag (3b), sub (optional, 1b -> not maskable), tail (8b) -> M = 3!
        # hdr is NOT maskable because NonZeroHeader.can_be_zero is False!
        assert cd_unit.types["interop.consts.InteropPacket"].mask_bits == 3

        cd_cpp = tmp / "cd_cpp"
        cd_cs = tmp / "cd_cs"
        cd_py = tmp / "cd_py"
        cd_js = tmp / "cd_js"
        subprocess.run(
            [
                sys.executable, str(repo / "tools" / "bistroc.py"), str(const_dir_schema),
                "--Werror",
                "--cpp-out", str(cd_cpp),
                "--csharp-out", str(cd_cs),
                "--python-out", str(cd_py),
                "--js-out", str(cd_js),
            ],
            check=True,
        )
        sys.path.insert(0, str(cd_py))
        import const_directives_bistro as cd_mod

        # Exact LSB-first bit placement checks
        assert cd_mod.NonZeroHeader().encode() == bytes([0x01])
        assert cd_mod.HighBitHeader().encode() == bytes([0x80])
        assert cd_mod.NonZeroHeader.decode(bytes([0x01])) == (cd_mod.NonZeroHeader(), 1)
        assert cd_mod.HighBitHeader.decode(bytes([0x80])) == (cd_mod.HighBitHeader(), 1)

        # DeviceCommand: byte 0 is 0x01 (bit 1 + reserved 7), byte 1.. is CommandHeader
        dc_sparse_tx = cd_mod.DeviceCommand(cmd=cd_mod.CommandHeader())
        dc_sparse_wire = dc_sparse_tx.encode()
        assert dc_sparse_wire[0] == 0x01
        assert dc_sparse_wire[1:] == cd_mod.CommandHeader().encode()

        dc_full_tx = cd_mod.DeviceCommand(
            cmd=cd_mod.CommandHeader(seq=19, ack_required=True, opcode=0x5A, arg=1024)
        )
        dc_full_wire = dc_full_tx.encode()
        assert dc_full_wire[0] == 0x01
        assert dc_full_wire[1:] == dc_full_tx.cmd.encode()

        ip_zero_tx = cd_mod.InteropPacket()
        ip_zero_wire = ip_zero_tx.encode()
        assert cd_mod.InteropPacket.decode(ip_zero_wire) == (ip_zero_tx, len(ip_zero_wire))

        ip_pop_tx = cd_mod.InteropPacket(
            zc=cd_mod.ZeroableConsts(val=777),
            tag=5,
            sub=dc_full_tx,
            tail=0x12345678,
        )
        ip_pop_wire = ip_pop_tx.encode()
        assert cd_mod.InteropPacket.decode(ip_pop_wire) == (ip_pop_tx, len(ip_pop_wire))

        # Python INVALID_CONSTANT vs INVALID_PADDING checks
        try:
            cd_mod.DeviceCommand.decode(bytes([0x00, *dc_sparse_wire[1:]]))
            raise AssertionError("Expected INVALID_CONSTANT on flipped bit 0 of DeviceCommand")
        except cd_mod.BistroCodecError as exc:
            assert exc.code == cd_mod.BistroErrorCode.INVALID_CONSTANT

        try:
            cd_mod.DeviceCommand.decode(bytes([0x03, *dc_sparse_wire[1:]]))
            raise AssertionError("Expected INVALID_PADDING on non-zero reserved bit in DeviceCommand")
        except cd_mod.BistroCodecError as exc:
            assert exc.code == cd_mod.BistroErrorCode.INVALID_PADDING

        # Corrupt bytes across low, middle, and high chunks of the 72-bit unaligned `byte` sequence in InteropPacket
        bad_ip_wires: list[bytes] = []
        for corrupt_byte_idx in (2, 6, 10):
            mut = bytearray(ip_zero_wire)
            mut[corrupt_byte_idx] ^= 0x10
            bad_ip_wires.append(bytes(mut))
            try:
                cd_mod.InteropPacket.decode(mut)
                raise AssertionError(f"Expected INVALID_CONSTANT on corrupt byte {corrupt_byte_idx}")
            except cd_mod.BistroCodecError as exc:
                assert exc.code == cd_mod.BistroErrorCode.INVALID_CONSTANT

        # C++23 verification (including ASan + UBSan if supported by compiler, plus -O2 -Wsign-conversion)
        cd_cpp_src = tmp / "check_const_dir.cpp"
        cd_cpp_exe = tmp / "check_const_dir"
        cd_cpp_src.write_text(f'''\
#include <array>
#include <optional>
#include <span>
#include "const_directives.bistro.hpp"

using namespace interop::consts;

static_assert( kSchemaHash == 0x{cd_mod.SCHEMA_HASH:08X}u );
static_assert( BIT_HI == 1u );
static_assert( SYNC_A == 0xAAu );
static_assert( SYNC_B == 0x55u );

template <typename T>
static bool check_rt( const T& tx, std::span<const uint8_t> exp )
{{
	std::array<uint8_t, bistro::traits<T>::max_bytes> wire{{}};
	const auto w = bistro::encode( tx, wire );
	if ( !w || *w != exp.size() )
		return false;
	for ( size_t i = 0; i < exp.size(); ++i )
		if ( wire[i] != exp[i] )
			return false;
	T rx{{}};
	const auto r = bistro::decode( exp, rx );
	return r && *r == exp.size() && rx == tx;
}}

int main()
{{
	if ( !check_rt( NonZeroHeader{{}}, std::array<uint8_t, 1>{{ 0x01u }} ) )
		return 1;
	if ( !check_rt( HighBitHeader{{}}, std::array<uint8_t, 1>{{ 0x80u }} ) )
		return 2;

	const std::array<uint8_t, {len(dc_sparse_wire)}> exp_dc_sp{{ {hex_array(dc_sparse_wire)} }};
	if ( !check_rt( DeviceCommand{{}}, exp_dc_sp ) )
		return 3;

	const std::array<uint8_t, {len(dc_full_wire)}> exp_dc_full{{ {hex_array(dc_full_wire)} }};
	const DeviceCommand dc_full{{
		.cmd = CommandHeader{{ .seq = 19, .ack_required = true, .opcode = 0x5Au, .arg = 1024u }},
	}};
	if ( !check_rt( dc_full, exp_dc_full ) )
		return 4;

	const std::array<uint8_t, {len(ip_zero_wire)}> exp_ip_zero{{ {hex_array(ip_zero_wire)} }};
	if ( !check_rt( InteropPacket{{}}, exp_ip_zero ) )
		return 5;

	const std::array<uint8_t, {len(ip_pop_wire)}> exp_ip_pop{{ {hex_array(ip_pop_wire)} }};
	const InteropPacket ip_pop{{
		.zc = ZeroableConsts{{ .val = 777u }},
		.hdr = NonZeroHeader{{}},
		.tag = 5u,
		.sub = dc_full,
		.tail = 0x12345678u,
	}};
	if ( !check_rt( ip_pop, exp_ip_pop ) )
		return 6;

	// Flipped bit 0 -> INVALID_CONSTANT; flipped reserved bit 1 -> INVALID_PADDING
	{{
		auto bad_const = exp_dc_sp;
		bad_const[0] = 0x00u;
		DeviceCommand rx{{}};
		const auto r1 = bistro::decode( bad_const, rx );
		if ( r1 || r1.error() != bistro::error::INVALID_CONSTANT )
			return 7;

		auto bad_pad = exp_dc_sp;
		bad_pad[0] = 0x03u;
		const auto r2 = bistro::decode( bad_pad, rx );
		if ( r2 || r2.error() != bistro::error::INVALID_PADDING )
			return 8;
	}}

	// Multi-chunk 72-bit unaligned constant corruption checks
	for ( const size_t idx : {{ size_t{{ 2 }}, size_t{{ 6 }}, size_t{{ 10 }} }} )
	{{
		auto bad = exp_ip_zero;
		bad[idx] ^= 0x10u;
		InteropPacket rx{{}};
		const auto r = bistro::decode( bad, rx );
		if ( r || r.error() != bistro::error::INVALID_CONSTANT )
			return 9;
	}}

	return 0;
}}
''', encoding="utf-8")
        subprocess.run(
            [
                args.cxx, "-std=c++23", "-O2", "-fno-exceptions", "-fno-rtti",
                "-Wall", "-Wextra", "-Werror", "-Wsign-conversion",
                f"-I{repo / 'src'}", f"-I{cd_cpp}", str(cd_cpp_src), "-o", str(cd_cpp_exe),
            ],
            check=True,
        )
        subprocess.run([str(cd_cpp_exe)], check=True)

        # Also verify OP_CONST_BITS under ASan + UBSan if supported by host compiler
        cd_cpp_san_exe = tmp / "check_const_dir_san"
        san_compile = subprocess.run(
            [
                args.cxx, "-std=c++23", "-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra", "-Werror", "-Wsign-conversion",
                f"-I{repo / 'src'}", f"-I{cd_cpp}", str(cd_cpp_src), "-o", str(cd_cpp_san_exe),
            ],
            capture_output=True,
            text=True,
        )
        if san_compile.returncode == 0:
            subprocess.run([str(cd_cpp_san_exe)], check=True)

        # C# verification + zero heap allocation check
        if args.dotnet:
            cs_cd_dir = tmp / "cs_const_dir_app"
            cs_cd_dir.mkdir(exist_ok=True)
            (cs_cd_dir / "CsConstDir.csproj").write_text(f'''\
<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>{tfm}</TargetFramework>
    <ImplicitUsings>disable</ImplicitUsings>
    <Nullable>enable</Nullable>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="{repo / 'src' / 'Bistro.NET' / 'Bistro.NET.csproj'}" />
    <Compile Include="{cd_cs}/*.cs" />
  </ItemGroup>
</Project>
''', encoding="utf-8")
            (cs_cd_dir / "Program.cs").write_text(f'''\
using System;
using Bistro;
using Interop.Consts;

internal static class Program
{{
    static int Main()
    {{
        uint sh = BistroSchema.SchemaHash;
        if (sh != 0x{cd_mod.SCHEMA_HASH:08X}u) return 1;
        Span<byte> buf = stackalloc byte[256];

        if (default(NonZeroHeader).Encode(buf, out int n) != BistroError.Ok || n != 1 || buf[0] != 0x01) return 2;
        if (default(HighBitHeader).Encode(buf, out n) != BistroError.Ok || n != 1 || buf[0] != 0x80) return 3;

        ReadOnlySpan<byte> expDcSp = new byte[] {{ {hex_array_cs(dc_sparse_wire)} }};
        var dcSp = default(DeviceCommand);
        if (dcSp.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expDcSp)) return 4;
        if (DeviceCommand.Decode(expDcSp, out var dcSpRx, out int nr) != BistroError.Ok || nr != expDcSp.Length || dcSpRx != dcSp) return 5;

        ReadOnlySpan<byte> expDcFull = new byte[] {{ {hex_array_cs(dc_full_wire)} }};
        var dcFull = new DeviceCommand
        {{
            Cmd = new CommandHeader {{ Seq = 19, AckRequired = true, Opcode = 0x5A, Arg = 1024 }},
        }};
        if (dcFull.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expDcFull)) return 6;
        if (DeviceCommand.Decode(expDcFull, out var dcFullRx, out nr) != BistroError.Ok || nr != expDcFull.Length || dcFullRx != dcFull) return 7;

        ReadOnlySpan<byte> expIpZero = new byte[] {{ {hex_array_cs(ip_zero_wire)} }};
        var ipZero = default(InteropPacket);
        if (ipZero.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expIpZero)) return 8;
        if (InteropPacket.Decode(expIpZero, out var ipZeroRx, out nr) != BistroError.Ok || nr != expIpZero.Length || ipZeroRx != ipZero) return 9;

        ReadOnlySpan<byte> expIpPop = new byte[] {{ {hex_array_cs(ip_pop_wire)} }};
        var ipPop = new InteropPacket
        {{
            Zc = new ZeroableConsts {{ Val = 777 }},
            Hdr = default,
            Tag = 5,
            Sub = dcFull,
            Tail = 0x12345678u,
        }};
        if (ipPop.Encode(buf, out n) != BistroError.Ok || !buf[..n].SequenceEqual(expIpPop)) return 10;
        if (InteropPacket.Decode(expIpPop, out var ipPopRx, out nr) != BistroError.Ok || nr != expIpPop.Length || ipPopRx != ipPop) return 11;

        // InvalidConstant vs InvalidPadding
        Span<byte> mutDc = stackalloc byte[expDcSp.Length];
        expDcSp.CopyTo(mutDc);
        mutDc[0] = 0x00;
        if (DeviceCommand.Decode(mutDc, out _, out _) != BistroError.InvalidConstant) return 12;
        mutDc[0] = 0x03;
        if (DeviceCommand.Decode(mutDc, out _, out _) != BistroError.InvalidPadding) return 13;

        Span<byte> mutIp = stackalloc byte[expIpZero.Length];
        foreach (int idx in new[] {{ 2, 6, 10 }})
        {{
            expIpZero.CopyTo(mutIp);
            mutIp[idx] ^= 0x10;
            if (InteropPacket.Decode(mutIp, out _, out _) != BistroError.InvalidConstant) return 14;
        }}

        // Zero managed heap allocation check
        long before = GC.GetAllocatedBytesForCurrentThread();
        for (int i = 0; i < 64; i++)
        {{
            if (ipPop.Encode(buf, out n) != BistroError.Ok) return 15;
            if (InteropPacket.Decode(buf[..n], out ipPopRx, out nr) != BistroError.Ok) return 16;
            if (ipPopRx != ipPop) return 17;
        }}
        if (GC.GetAllocatedBytesForCurrentThread() - before != 0) return 18;
        return 0;
    }}
}}
''', encoding="utf-8")
            cd_build_cmd = [
                args.dotnet, "build", str(cs_cd_dir / "CsConstDir.csproj"),
                "-c", "Release",
                f"-p:BistroTargetFramework={tfm}",
                "-p:UseAppHost=false",
                "-p:NuGetAudit=false",
                f"-p:CustomAfterMicrosoftCommonTargets={offline_targets}",
            ]
            packs_dir = Path("/usr/share/dotnet/packs")
            if packs_dir.is_dir():
                cd_build_cmd.append(f"-p:RestoreSources={packs_dir}")
            subprocess.run(cd_build_cmd, check=True, env=env)
            subprocess.run(
                [args.dotnet, str(cs_cd_dir / "bin" / "Release" / tfm / "CsConstDir.dll")],
                check=True,
                env=env,
            )

        # JS ESM + Playground verification for `bit`, `byte`, `0b` literals, and `InvalidConstant`
        if args.node:
            (cd_js / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            js_cd_test = cd_js / "check_const_dir.mjs"
            js_cd_test.write_text(f'''\
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {{
  SCHEMA_HASH, BistroCodecError, BistroErrorCode,
  ZeroableConsts, NonZeroHeader, HighBitHeader, CommandHeader, DeviceCommand, InteropPacket,
}} from "./const_directives.bistro.js";

assert.equal(SCHEMA_HASH, 0x{cd_mod.SCHEMA_HASH:08X});
assert.deepEqual([...new NonZeroHeader().encode()], [0x01]);
assert.deepEqual([...new HighBitHeader().encode()], [0x80]);

const expDcSp = [{hex_array_js(dc_sparse_wire)}];
assert.deepEqual([...new DeviceCommand().encode()], expDcSp);
assert.deepEqual(DeviceCommand.decode(new Uint8Array(expDcSp)).value, new DeviceCommand());

const expDcFull = [{hex_array_js(dc_full_wire)}];
const dcFull = new DeviceCommand({{
  cmd: new CommandHeader({{ seq: 19, ack_required: true, opcode: 0x5A, arg: 1024 }}),
}});
assert.deepEqual([...dcFull.encode()], expDcFull);
assert.deepEqual(DeviceCommand.decode(new Uint8Array(expDcFull)).value, dcFull);

const expIpZero = [{hex_array_js(ip_zero_wire)}];
assert.deepEqual([...new InteropPacket().encode()], expIpZero);
assert.deepEqual(InteropPacket.decode(new Uint8Array(expIpZero)).value, new InteropPacket());

const expIpPop = [{hex_array_js(ip_pop_wire)}];
const ipPop = new InteropPacket({{
  zc: new ZeroableConsts({{ val: 777 }}),
  hdr: new NonZeroHeader(),
  tag: 5,
  sub: dcFull,
  tail: 0x12345678,
}});
assert.deepEqual([...ipPop.encode()], expIpPop);
assert.deepEqual(InteropPacket.decode(new Uint8Array(expIpPop)).value, ipPop);

// InvalidConstant vs InvalidPadding in JS
assert.throws(
  () => DeviceCommand.decode(new Uint8Array([0x00, ...expDcSp.slice(1)])),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.INVALID_CONSTANT,
);
assert.throws(
  () => DeviceCommand.decode(new Uint8Array([0x03, ...expDcSp.slice(1)])),
  (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.INVALID_PADDING,
);
for (const idx of [2, 6, 10]) {{
  const mut = new Uint8Array(expIpZero);
  mut[idx] ^= 0x10;
  assert.throws(
    () => InteropPacket.decode(mut),
    (e) => e instanceof BistroCodecError && e.code === BistroErrorCode.INVALID_CONSTANT,
  );
}}

// Playground verification
const html = fs.readFileSync({str(repo / 'tools' / 'playground.html')!r}, "utf8");
const scriptMatch = /<script>([\\s\\S]*?)<\\/script>/.exec(html);
assert.ok(scriptMatch);
function makeDummyEl() {{
  return {{
    value: "", textContent: "", innerHTML: "", title: "", disabled: false,
    scrollTop: 0, scrollLeft: 0, dataset: {{}}, style: {{ setProperty() {{}} }},
    classList: {{ add() {{}}, remove() {{}}, toggle() {{}} }},
    addEventListener() {{}}, appendChild() {{}}, append() {{}},
    querySelectorAll() {{ return []; }}, closest() {{ return null; }},
    get firstElementChild() {{ if (!this._fc) this._fc = {{ innerHTML: "" }}; return this._fc; }},
  }};
}}
const elCache = new Map();
const ctx = vm.createContext({{
  console, TextEncoder, TextDecoder, Uint8Array, ArrayBuffer, DataView, BigInt, Math,
  Number, String, Boolean, Object, Array, Map, Set, Error, SyntaxError, TypeError,
  RangeError, RegExp, JSON, parseInt, setTimeout: () => 0, clearTimeout: () => {{}},
  navigator: {{ clipboard: {{ writeText() {{}} }} }},
  window: {{ addEventListener() {{}}, matchMedia: () => ({{ matches: false }}) }},
  document: {{
    documentElement: {{ setAttribute() {{}} }}, body: {{ style: {{}} }},
    getElementById(id) {{ if (!elCache.has(id)) elCache.set(id, makeDummyEl()); return elCache.get(id); }},
    createElement() {{ return makeDummyEl(); }}, querySelectorAll() {{ return []; }},
  }},
}});
vm.runInContext(
  scriptMatch[1] + "\\nglobalThis.__pg = {{ compileBistroSchema, serializeAnnotated, decodeAnnotated, loadPreset, state, els }};",
  ctx,
);
const pg = ctx.__pg;

const badCases = {[[src, needle] for _, src, needle in const_dir_bad_cases]!r};
for (const [badSrc, needle] of badCases) {{
  assert.throws(
    () => pg.compileBistroSchema(badSrc),
    (e) => e.message.includes(needle),
    `Playground did not reject ${{badSrc}} with ${{needle}}`,
  );
}}

assert.equal(pg.compileBistroSchema({sh_bit_lit!r}).schemaHash, {h_bit_lit});
assert.equal(pg.compileBistroSchema({sh_bit_const!r}).schemaHash, {h_bit_const});
assert.equal(pg.compileBistroSchema({sh_byte_hex!r}).schemaHash, {h_byte_hex});
assert.equal(pg.compileBistroSchema({sh_byte_dec!r}).schemaHash, {h_byte_dec});
assert.equal(pg.compileBistroSchema({sh_bit8!r}).schemaHash, {h_bit8});
assert.equal(pg.compileBistroSchema({sh_byte1!r}).schemaHash, {h_byte1});

const pgCd = pg.compileBistroSchema({const_dir_schema_text!r});
assert.equal(pgCd.schemaHash, 0x{cd_mod.SCHEMA_HASH:08X});
const pgDc = pgCd.types.get("interop.consts.DeviceCommand");
const pgIp = pgCd.types.get("interop.consts.InteropPacket");
assert.deepEqual([...pg.serializeAnnotated(pgDc, {{}}).wireBytes], expDcSp);
assert.deepEqual(
  [...pg.serializeAnnotated(pgDc, {{ cmd: {{ seq: 19, ack_required: true, opcode: 0x5A, arg: 1024 }} }}).wireBytes],
  expDcFull,
);
assert.deepEqual([...pg.serializeAnnotated(pgIp, {{}}).wireBytes], expIpZero);
assert.deepEqual(
  [...pg.serializeAnnotated(pgIp, {{
    zc: {{ val: 777 }},
    hdr: {{}},
    tag: 5,
    sub: {{ cmd: {{ seq: 19, ack_required: true, opcode: 0x5A, arg: 1024 }} }},
    tail: 0x12345678,
  }}).wireBytes],
  expIpPop,
);
assert.throws(
  () => pg.decodeAnnotated(pgDc, new Uint8Array([0x00, ...expDcSp.slice(1)])),
  /InvalidConstant:/,
);
for (const idx of [2, 6, 10]) {{
  const mut = new Uint8Array(expIpZero);
  mut[idx] ^= 0x10;
  assert.throws(() => pg.decodeAnnotated(pgIp, mut), /InvalidConstant:/);
}}

// Verify new "interop" preset loads and encodes cleanly in Playground
pg.loadPreset("interop");
assert.equal(pg.els.schemaError.textContent, "");
assert.equal(pg.els.payloadError.textContent, "");
assert.equal(pg.state.result.wireBytes[0], 0xAA);
assert.equal(pg.state.result.wireBytes[1], 0x55);
assert.equal(pg.state.result.wireBytes[2], 0x01);
''', encoding="utf-8")
            subprocess.run([args.node, str(js_cd_test)], check=True)

        # ------------------------------------------------------------------
        # Exact-zero qnorm/fixed zero-ability, sparse rejection, & Mode 0/1 parity
        # ------------------------------------------------------------------
        qzero_bad_cases = [
            (
                "sparse_qnorm_out_of_range",
                'syntax = "bistro1"; package p; struct S { sparse qnorm8<1.0, 10.0> x; }',
                "zeroable",
            ),
            (
                "sparse_qnorm_non_exact_zero",
                'syntax = "bistro1"; package p; struct S { sparse qnorm2<-1.0, 3.0> x; }',
                "zeroable",
            ),
            (
                "sparse_qnorm_non_exact_zero_asym",
                'syntax = "bistro1"; package p; struct S { sparse qnorm8<-10.0, 1.0> x; }',
                "zeroable",
            ),
            (
                "sparse_fixed_out_of_range",
                'syntax = "bistro1"; package p; struct S { sparse fixed<1.0, 10.0, 0.5> x; }',
                "zeroable",
            ),
            (
                "sparse_fixed_non_exact_zero",
                'syntax = "bistro1"; package p; struct S { sparse fixed<-1.5, 1.5, 1.0> x; }',
                "zeroable",
            ),
        ]
        for label, bad_src, needle in qzero_bad_cases:
            bad_path = tmp / f"bad_qz_{label}.bistro"
            bad_path.write_text(bad_src, encoding="utf-8")
            try:
                bistroc.compile_schema(bad_path)
                raise AssertionError(f"Expected BistroError ({needle}) for {label}")
            except bistroc.BistroError as exc:
                assert needle in str(exc), f"{label}: expected {needle!r} in {exc!r}"

        qzero_schema_text = '''syntax = "bistro1";
package quant.zero;

message ExactZeroMix {
  qnorm4<-110.0, 40.0> qn_exact;
  qnorm2<-1.0, 3.0> qn_nozero;
  fixed<-1.5, 1.5, 1.0> fx_nozero;
  fixed<-40.0, 85.0, 0.25> fx_exact;
  sparse qnorm4<-110.0, 40.0> sp_qn;
  sparse fixed<-40.0, 85.0, 0.25> sp_fx;
}
'''
        qz_schema = tmp / "quant_zero.bistro"
        qz_schema.write_text(qzero_schema_text, encoding="utf-8")
        qz_unit = bistroc.compile_schema(qz_schema)
        qz_decl = qz_unit.types["quant.zero.ExactZeroMix"]
        assert isinstance(qz_decl, bistroc.MessageDecl)
        assert qz_decl.can_be_zero is False
        # Only qn_exact and fx_exact are maskable; qn_nozero & fx_nozero have no exact zero,
        # and scalar sp_qn / sp_fx have 1-bit zero forms.
        assert [f.name for f in qz_decl.named_fields if f.maskable] == ["qn_exact", "fx_exact"]
        f_qn_exact = next(f for f in qz_decl.named_fields if f.name == "qn_exact")
        assert f_qn_exact.type is not None and f_qn_exact.type.qnorm_exact_zero and f_qn_exact.type.qnorm_q_zero == 11

        qz_cpp, qz_py, qz_cs, qz_js = tmp / "qz_cpp", tmp / "qz_py", tmp / "qz_cs", tmp / "qz_js"
        qz_args = [str(qz_schema), "--cpp-out", str(qz_cpp), "--python-out", str(qz_py)]
        if args.dotnet:
            qz_args += ["--csharp-out", str(qz_cs)]
        if args.node:
            qz_args += ["--js-out", str(qz_js)]
        assert bistroc.main(qz_args) == 0

        sys.path.insert(0, str(qz_py))
        import quant_zero_bistro as qz_mod

        # Mode 0 (both maskable fields non-zero, sp_qn=0 suppressed, qn_nozero=0.5->q=1, fx_nozero=0.5->q=2)
        # Wait: also test Mode 0 with qn_exact=0.0 & fx_exact=20.0 (saving 4b vs 2b mask -> Mode 1!)
        # vs Mode 0 when qn_exact=0.0 is written inline (we check Mode 0 by forcing fx_exact != 0 AND qn_exact=0
        # wait: 4b > 2b mask so Mode 1 wins when qn_exact=0! To test Mode 0 decoding q=11 on qn_exact=0.0,
        # we also test a struct wrapper!).
        qz_mode1 = qz_mod.ExactZeroMix(
            qn_exact=0.0,
            qn_nozero=0.33333334,
            fx_nozero=0.5,
            fx_exact=0.0,
            sp_qn=0.0,
            sp_fx=0.0,
        )
        qz_m1_wire = qz_mode1.encode()
        qz_m1_dec, _ = qz_mod.ExactZeroMix.decode(qz_m1_wire)
        assert qz_m1_dec.qn_exact == 0.0 and qz_m1_dec.fx_exact == 0.0
        assert qz_m1_dec.sp_qn == 0.0 and qz_m1_dec.sp_fx == 0.0
        assert qz_m1_dec.fx_nozero == 0.5  # NOT falsely suppressed to 0.0!

        # Construct Mode 0 wire manually for ExactZeroMix with qn_exact=0.0 (q=11) to verify
        # exact +0.0f decode even when unsuppressed (naive double math gives -1.42e-14!)
        # Mode 0: hdr=0 (1b) | qn_exact=11 (4b) | qn_nozero=1 (2b) | fx_nozero=2 (2b) | fx_exact=160 (9b) | sp_qn=1,11 (5b) | sp_fx=0 (1b)
        qz_m0_bits = (
            (0 << 0)
            | (11 << 1)
            | (1 << 5)
            | (2 << 7)
            | (160 << 9)
            | (1 << 18)
            | (11 << 19)
            | (0 << 23)
        )
        qz_m0_wire = qz_m0_bits.to_bytes(3, "little")
        qz_m0_dec, qz_m0_n = qz_mod.ExactZeroMix.decode(qz_m0_wire)
        assert qz_m0_n == 3
        assert qz_m0_dec.qn_exact == 0.0 and qz_m0_dec.sp_qn == 0.0
        assert qz_m0_dec.fx_exact == 0.0 and qz_m0_dec.fx_nozero == 0.5

        # C++23 parity check
        cpp_qz_src = tmp / "check_qz.cpp"
        cpp_qz_bin = tmp / "check_qz"
        cpp_qz_src.write_text(f'''#include <array>
#include <bit>
#include <cstdint>
#include <span>
#include "quant_zero.bistro.hpp"

int main() {{
  using namespace quant::zero;
  static_assert( !bistro::traits<ExactZeroMix>::can_be_zero );
  const std::array<uint8_t, {len(qz_m1_wire)}> exp_m1 = {{{", ".join(str(b) for b in qz_m1_wire)}}};
  const std::array<uint8_t, {len(qz_m0_wire)}> exp_m0 = {{{", ".join(str(b) for b in qz_m0_wire)}}};

  ExactZeroMix tx{{ .qn_exact = 0.0f, .qn_nozero = 0.33333334f, .fx_nozero = 0.5f, .fx_exact = 0.0f, .sp_qn = 0.0f, .sp_fx = 0.0f }};
  std::array<uint8_t, bistro::traits<ExactZeroMix>::max_bytes> buf{{}};
  auto w = bistro::encode( tx, buf );
  if ( !w || *w != exp_m1.size() ) return 1;
  for ( size_t i = 0; i < exp_m1.size(); ++i ) if ( buf[i] != exp_m1[i] ) return 2;

  ExactZeroMix rx1{{}};
  auto r1 = bistro::decode( exp_m1, rx1 );
  if ( !r1 || *r1 != exp_m1.size() ) return 3;
  if ( std::bit_cast<uint32_t>( rx1.qn_exact ) != 0u || std::bit_cast<uint32_t>( rx1.sp_qn ) != 0u ) return 4;
  if ( rx1.fx_nozero != 0.5f || std::bit_cast<uint32_t>( rx1.fx_exact ) != 0u ) return 5;

  ExactZeroMix rx0{{}};
  auto r0 = bistro::decode( exp_m0, rx0 );
  if ( !r0 || *r0 != exp_m0.size() ) return 6;
  if ( std::bit_cast<uint32_t>( rx0.qn_exact ) != 0u || std::bit_cast<uint32_t>( rx0.sp_qn ) != 0u ) return 7;
  if ( rx0.fx_nozero != 0.5f || std::bit_cast<uint32_t>( rx0.fx_exact ) != 0u ) return 8;
  return 0;
}}
''', encoding="utf-8")
        subprocess.run(
            [args.cxx, "-std=c++23", "-fno-exceptions", "-fno-rtti", "-Wall", "-Wextra", "-Werror",
             f"-I{repo / 'src'}", f"-I{qz_cpp}", str(cpp_qz_src), "-o", str(cpp_qz_bin)],
            check=True,
        )
        subprocess.run([str(cpp_qz_bin)], check=True)

        if args.dotnet:
            cs_qz_dir = tmp / "cs_qz_app"
            cs_qz_dir.mkdir(parents=True, exist_ok=True)
            for gcs in qz_cs.glob("*.cs"):
                shutil.copy2(gcs, cs_qz_dir / gcs.name)
            (cs_qz_dir / "CsQzTest.csproj").write_text(f'''<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>{tfm}</TargetFramework>
    <LangVersion>12</LangVersion>
    <Nullable>enable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="{(repo / 'src' / 'Bistro.NET' / 'Bistro.NET.csproj').as_posix()}" />
  </ItemGroup>
</Project>
''', encoding="utf-8")
            (cs_qz_dir / "Program.cs").write_text(f'''using System;
using Bistro;
using Quant.Zero;

static class Program {{
  static int Main() {{
    byte[] expM1 = new byte[] {{ {", ".join(str(b) for b in qz_m1_wire)} }};
    byte[] expM0 = new byte[] {{ {", ".join(str(b) for b in qz_m0_wire)} }};
    var tx = new ExactZeroMix {{
      QnExact = 0.0f, QnNozero = 0.33333334f, FxNozero = 0.5f, FxExact = 0.0f, SpQn = 0.0f, SpFx = 0.0f
    }};
    Span<byte> buf = stackalloc byte[ExactZeroMix.MaxBytes];
    if (tx.Encode(buf, out int w) != BistroError.Ok || !buf[..w].SequenceEqual(expM1)) return 1;
    if (ExactZeroMix.Decode(expM1, out var rx1, out int r1) != BistroError.Ok || r1 != expM1.Length) return 2;
    if (BitConverter.SingleToUInt32Bits(rx1.QnExact) != 0u || BitConverter.SingleToUInt32Bits(rx1.SpQn) != 0u) return 3;
    if (rx1.FxNozero != 0.5f || BitConverter.SingleToUInt32Bits(rx1.FxExact) != 0u) return 4;
    if (ExactZeroMix.Decode(expM0, out var rx0, out int r0) != BistroError.Ok || r0 != expM0.Length) return 5;
    if (BitConverter.SingleToUInt32Bits(rx0.QnExact) != 0u || BitConverter.SingleToUInt32Bits(rx0.SpQn) != 0u) return 6;
    if (rx0.FxNozero != 0.5f || BitConverter.SingleToUInt32Bits(rx0.FxExact) != 0u) return 7;
    return 0;
  }}
}}
''', encoding="utf-8")
            qz_build_cmd = [
                args.dotnet, "build", str(cs_qz_dir / "CsQzTest.csproj"),
                "-c", "Release",
                f"-p:BistroTargetFramework={tfm}",
                "-p:UseAppHost=false",
                "-p:NuGetAudit=false",
                f"-p:CustomAfterMicrosoftCommonTargets={offline_targets}",
            ]
            packs_dir = Path("/usr/share/dotnet/packs")
            if packs_dir.is_dir():
                qz_build_cmd.append(f"-p:RestoreSources={packs_dir}")
            subprocess.run(qz_build_cmd, check=True, env=env)
            subprocess.run(
                [args.dotnet, str(cs_qz_dir / "bin" / "Release" / tfm / "CsQzTest.dll")],
                check=True,
                env=env,
            )

        if args.node:
            (qz_js / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
            js_qz_test = qz_js / "check_qz.mjs"
            js_qz_test.write_text(f'''import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {{ ExactZeroMix }} from "./quant_zero.bistro.js";

const expM1 = [{", ".join(str(b) for b in qz_m1_wire)}];
const expM0 = [{", ".join(str(b) for b in qz_m0_wire)}];

const tx = new ExactZeroMix({{
  qn_exact: 0, qn_nozero: 0.33333334, fx_nozero: 0.5, fx_exact: 0, sp_qn: 0, sp_fx: 0,
}});
assert.deepEqual([...tx.encode()], expM1);
const rx1 = ExactZeroMix.decode(new Uint8Array(expM1)).value;
assert.equal(Object.is(rx1.qn_exact, 0), true);
assert.equal(Object.is(rx1.sp_qn, 0), true);
assert.equal(rx1.fx_nozero, 0.5);
const rx0 = ExactZeroMix.decode(new Uint8Array(expM0)).value;
assert.equal(Object.is(rx0.qn_exact, 0), true);
assert.equal(Object.is(rx0.sp_qn, 0), true);
assert.equal(rx0.fx_nozero, 0.5);

// Playground parity
const html = fs.readFileSync({str(repo / "tools" / "playground.html")!r}, "utf8");
const scriptMatch = html.match(/<script>([\\s\\S]*)<\\/script>/);
assert.ok(scriptMatch);
function makeDummyEl() {{
  return {{
    value: "", textContent: "", innerHTML: "", title: "", disabled: false,
    scrollTop: 0, scrollLeft: 0, dataset: {{}}, style: {{ setProperty() {{}} }},
    classList: {{ add() {{}}, remove() {{}}, toggle() {{}}, contains() {{ return false; }} }},
    addEventListener() {{}}, appendChild() {{}}, append() {{}},
    querySelectorAll() {{ return []; }}, closest() {{ return null; }},
    get firstElementChild() {{ if (!this._fc) this._fc = {{ innerHTML: "" }}; return this._fc; }},
  }};
}}
const elCache = new Map();
const ctx = vm.createContext({{
  console, TextEncoder, TextDecoder, Uint8Array, ArrayBuffer, DataView, BigInt, Math,
  Number, String, Boolean, Object, Array, Map, Set, Error, SyntaxError, TypeError,
  RangeError, RegExp, JSON, parseInt, setTimeout: () => 0, clearTimeout: () => {{}},
  navigator: {{ clipboard: {{ writeText() {{}} }} }},
  window: {{ addEventListener() {{}}, matchMedia: () => ({{ matches: false }}) }},
  document: {{
    documentElement: {{ setAttribute() {{}} }}, body: {{ style: {{}} }},
    getElementById(id) {{ if (!elCache.has(id)) elCache.set(id, makeDummyEl()); return elCache.get(id); }},
    createElement() {{ return makeDummyEl(); }}, querySelectorAll() {{ return []; }},
  }},
}});
vm.runInContext(
  scriptMatch[1] + "\\nglobalThis.__pg = {{ compileBistroSchema, serializeAnnotated, decodeAnnotated }};",
  ctx,
);
const pg = ctx.__pg;
for (const [badSrc, needle] of {[[src, needle] for _, src, needle in qzero_bad_cases]!r}) {{
  assert.throws(() => pg.compileBistroSchema(badSrc), (e) => e.message.includes(needle));
}}
const pgQz = pg.compileBistroSchema({qzero_schema_text!r});
const pgDecl = pgQz.types.get("quant.zero.ExactZeroMix");
assert.equal(pgDecl.canBeZero, false);
assert.deepEqual([...pg.serializeAnnotated(pgDecl, {{
  qn_exact: 0, qn_nozero: 0.33333334, fx_nozero: 0.5, fx_exact: 0, sp_qn: 0, sp_fx: 0,
}}).wireBytes], expM1);
const pgDec0 = pg.decodeAnnotated(pgDecl, new Uint8Array(expM0)).decodedValue;
assert.equal(Object.is(pgDec0.qn_exact, 0), true);
assert.equal(Object.is(pgDec0.sp_qn, 0), true);
assert.equal(pgDec0.fx_nozero, 0.5);
''', encoding="utf-8")
            subprocess.run([args.node, str(js_qz_test)], check=True)

        # ------------------------------------------------------------------
        # Markdown documentation generator (--markdown-out / --md-out)
        # ------------------------------------------------------------------
        md_dir = tmp / "md_schemas"
        (md_dir / "sub").mkdir(parents=True, exist_ok=True)
        (md_dir / "sub" / "shared.bistro").write_text('''// Shared sensor primitives.
syntax = "bistro1";
package demo.shared;

// 2D normalized vector.
struct Vec2 {
  qnorm10<-1.0, 1.0> x; // X axis
  qnorm10<-1.0, 1.0> y; // Y axis
}
''', encoding="utf-8")
        (md_dir / "protocol.bistro").write_text('''/* Main device protocol schema.
 * Covers telemetry and commands.
 */
syntax = "bistro1";
package demo.proto;

import "sub/shared.bistro";

// Sync word byte.
const SYNC = 0xA5; // 165 decimal

/// Operating mode.
enum Mode : ubits2 {
  IDLE = 0; // Default idle mode
  RUN = 1;  // Active sampling
}

/* Status bitmask */
flags Status : ubits4 {
  OK = 0;    // System healthy
  FAULT = 3; // Fault | latched
}

/**
 * Telemetry frame sent periodically.
 * Carries vector and readings.
 */
message Telemetry {
  byte SYNC; // Frame sync byte
  Mode mode; // Current mode
  ubits6 seq;
  demo.shared.Vec2 vec; // Sensor vector
  optional (optional sparse ubits7) readings[..8]; // Sparse readings
  fixed<-1.5, 1.5, 1.0> non_zero_fx; // Grid has no exact zero
  reserved 2; // Future use
  align 8; // Pad to byte boundary
}

// Top-level packet union.
union Packet {
  Ping; // Keep-alive ping
  Telemetry telemetry; // Full telemetry payload
}
''', encoding="utf-8")

        md_out = tmp / "md_out"
        assert bistroc.main([str(md_dir / "protocol.bistro"), "-I", str(md_dir), "--markdown-out", str(md_out)]) == 0
        proto_md = (md_out / "protocol.bistro.md").read_text(encoding="utf-8")
        shared_md = (md_out / "sub" / "shared.bistro.md").read_text(encoding="utf-8")

        # File-level comments, imports, and relative links
        assert "Main device protocol schema." in proto_md
        assert "Shared sensor primitives." in shared_md
        assert "[`sub/shared.bistro`](sub/shared.bistro.md)" in proto_md
        assert "[`demo.shared.Vec2`](sub/shared.bistro.md#vec2)" in proto_md

        # Constants, enum, flags, message, union comments (no Line or Details columns)
        assert "**Line:**" not in proto_md
        assert "| Line |" not in proto_md
        assert "| Details |" not in proto_md
        assert "| `SYNC` | `165` (`0xA5`) | Sync word byte.<br>165 decimal |" in proto_md
        assert "> Operating mode." in proto_md
        assert "| `IDLE` | `0` | Default idle mode |" in proto_md
        assert "| `FAULT` | `3` | `0x08` | Fault \\| latched |" in proto_md
        assert "**Kind:** `message` · **Wire:**" in proto_md
        assert "> Telemetry frame sent periodically.\n> Carries vector and readings." in proto_md
        assert "| *byte* | `byte 0xA5` | `8b` | Frame sync byte |" in proto_md
        assert "| `mode` | [`Mode`](#mode) | `2b` | Current mode |" in proto_md
        # Trailing comment on L30 MUST NOT bleed onto seq on L31!
        assert "| `seq` | `ubits6` | `6b` | — |" in proto_md
        assert "| `vec` | [`demo.shared.Vec2`](sub/shared.bistro.md#vec2) | `20b` | Sensor vector |" in proto_md
        assert "| `readings` | `optional` (`optional sparse` `ubits7`)`[..8]` | `1..77b` | Sparse readings |" in proto_md
        assert "| `non_zero_fx` | `fixed<-1.5, 1.5, 1>` | `2b` | Grid has no exact zero |" in proto_md
        assert "| *reserved* | `reserved 2` | `2b` | Future use |" in proto_md
        assert "| *align* | `align 8` | `0..7b` | Pad to byte boundary |" in proto_md
        assert "| `0` | `Ping` | *(unit)* | `0b` | `1b` | Keep-alive ping |" in proto_md
        assert "| `1` | `telemetry` | [`Telemetry`](#telemetry) |" in proto_md and "| Full telemetry payload |" in proto_md

        # --md-out alias produces identical output
        md_out_alias = tmp / "md_out_alias"
        assert bistroc.main([str(md_dir / "protocol.bistro"), "-I", str(md_dir), "--md-out", str(md_out_alias)]) == 0
        assert (md_out_alias / "protocol.bistro.md").read_text(encoding="utf-8") == proto_md
        assert (md_out_alias / "sub" / "shared.bistro.md").read_text(encoding="utf-8") == shared_md

        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
