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
    args = ap.parse_args()

    repo = args.repo.resolve()
    sys.path.insert(0, str(repo / "tools"))
    import bistroc

    tmp = Path(tempfile.mkdtemp(prefix="bistro_wire_compat_"))
    try:
        out_cpp = tmp / "cpp"
        out_py = tmp / "py"
        out_cs = tmp / "cs"
        bistroc_args = [
            str(repo / "tests" / "schemas" / "commands.bistro"),
            "-I", str(repo / "tests" / "schemas"),
            "--cpp-out", str(out_cpp),
            "--python-out", str(out_py),
        ]
        if args.dotnet:
            bistroc_args += ["--csharp-out", str(out_cs)]
        rc = bistroc.main(bistroc_args)
        assert rc == 0, f"bistroc failed: {rc}"

        sys.path.insert(0, str(out_py))
        import bistro_runtime as br
        import commands_bistro as cmd
        import common_bistro as cb

        # Verify Python float16 overflow parity (65520.0 -> +Inf 0x7C00) and wrong-length fixed array error
        ks_inf = cmd.KitchenSink(f16=65520.0)
        dec_inf, _ = cmd.KitchenSink.decode(ks_inf.encode())
        assert math.isinf(dec_inf.f16) and dec_inf.f16 > 0

        try:
            cmd.KitchenSink(fixed_arr=[0, 0, 0]).encode()
            raise AssertionError("Expected OUT_OF_RANGE for wrong-length fixed_arr")
        except br.BistroCodecError as exc:
            assert exc.code == br.BistroErrorCode.OUT_OF_RANGE

        # Build test vectors in Python and capture reference wire bytes.
        v_boot_full = cmd.BootloaderCommand(request_id=5, failed=True, cmd=cmd.Command.WRITE, param=0xA5).encode()
        v_boot_sparse = cmd.BootloaderCommand(request_id=5, failed=False, cmd=cmd.Command.VERSION, param=0).encode()
        v_boot_zero = cmd.BootloaderCommand().encode()

        v_weapon_typical = cmd.WeaponStatus(
            shot_counter=42,
            accel=None,
            battery=0.5,
            charging=True,
            ammo=17,
            flags=0,
            last_shot_delta=12,
            values=[],
        ).encode()
        # Near-zero unorm4 (0.01 * 15 = 0.15 < 0.5 -> q == 0) must be zero-suppressed identically across languages!
        v_weapon_near_zero = cmd.WeaponStatus(
            battery=0.01,
            accel=cb.AccelVec(x=0.0, y=0.0, z=0.0),
        ).encode()
        assert len(cmd.WeaponStatus(battery=0.01).encode()) == 2
        v_weapon_full = cmd.WeaponStatus(
            shot_counter=255,
            accel=cb.AccelVec(x=-1.0, y=0.0, z=1.0),
            battery=1.0,
            charging=True,
            ammo=200,
            flags=0xCAFE,
            last_shot_delta=65535,
            values=[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
        ).encode()
        v_weapon_opt_a = cmd.WeaponStatus(
            shot_counter=1,
            accel=None,
            battery=0.0,
            charging=False,
            ammo=0,
            flags=0,
            last_shot_delta=0,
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
            u24=0.75,
            s24=-0.25,
            raw=bytes([0xDE, 0xAD, 0xBE, 0xEF]),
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

        v_compound = cmd.CompoundArrays(
            fixed_vecs=[cb.AccelVec(x=-1.0, y=0.0, z=1.0), cb.AccelVec(x=0.0001, y=-0.0001, z=0.0)],
            cmds=[
                cmd.BootloaderCommand(request_id=3, failed=True, cmd=cmd.Command.HALT, param=9),
                cmd.BootloaderCommand(request_id=4, failed=False, cmd=cmd.Command.NOP, param=0),
            ],
            nz=cmd.NonZeroMessage(required_pkt=cmd.Packet.make_Ping(), tag_id=77),
        ).encode()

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
	static_assert( bistro::traits<WeaponStatus>::schema_hash == 0x{cmd.WeaponStatus.SCHEMA_HASH:08X}u );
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

	ok &= verify_vector( "weapon_typical",
		WeaponStatus{{
			.accel = std::nullopt, .battery = 0.5f, .flags = 0, .last_shot_delta = 12,
			.shot_counter = 42, .charging = true, .ammo = 17, .values = {{}},
		}},
		std::array<uint8_t, {len(v_weapon_typical)}>{{ {hex_array(v_weapon_typical)} }} );

	ok &= verify_vector( "weapon_near_zero",
		WeaponStatus{{
			.accel = AccelVec{{ 0.0f, 0.0f, 0.0f }}, .battery = 0.01f,
		}},
		std::array<uint8_t, {len(v_weapon_near_zero)}>{{ {hex_array(v_weapon_near_zero)} }} );

	ok &= verify_vector( "weapon_full",
		WeaponStatus{{
			.accel = AccelVec{{ -1.0f, 0.0f, 1.0f }}, .battery = 1.0f, .flags = 0xCAFEu, .last_shot_delta = 65535,
			.shot_counter = 255, .charging = true, .ammo = 200,
			.values = {{ {{ 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 }} }},
		}},
		std::array<uint8_t, {len(v_weapon_full)}>{{ {hex_array(v_weapon_full)} }} );

	ok &= verify_vector( "weapon_opt_a",
		WeaponStatus{{
			.accel = std::nullopt, .battery = 0.0f, .flags = 0, .last_shot_delta = 0,
			.shot_counter = 1, .charging = false, .ammo = 0,
			.values = {{ {{ 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0 }} }},
		}},
		std::array<uint8_t, {len(v_weapon_opt_a)}>{{ {hex_array(v_weapon_opt_a)} }} );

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
	sink.u24 = 0.75f;
	sink.s24 = -0.25f;
	sink.raw = {{ {{ 0xDEu, 0xADu, 0xBEu, 0xEFu }} }};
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
        where T : struct, IBistroCodec<T>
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
        uint hUnit = BistroSchema.SchemaHash;
        uint hBoot = BootloaderCommand.SchemaHash;
        uint hWeap = WeaponStatus.SchemaHash;
        uint hPkt = Packet.SchemaHash;
        uint hComp = CompoundArrays.SchemaHash;
        if (hUnit != 0x{cmd.SCHEMA_HASH:08X}u ||
            hBoot != 0x{cmd.BootloaderCommand.SCHEMA_HASH:08X}u ||
            hWeap != 0x{cmd.WeaponStatus.SCHEMA_HASH:08X}u ||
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

        ok &= Verify("weapon_typical",
            new WeaponStatus {{ ShotCounter = 42, Accel = null, Battery = 0.5f, Charging = true, Ammo = 17, Flags = 0, LastShotDelta = 12 }},
            new byte[] {{ {hex_array_cs(v_weapon_typical)} }});

        ok &= Verify("weapon_near_zero",
            new WeaponStatus {{ Accel = new AccelVec {{ X = 0.0f, Y = 0.0f, Z = 0.0f }}, Battery = 0.01f }},
            new byte[] {{ {hex_array_cs(v_weapon_near_zero)} }});

        var wf = new WeaponStatus
        {{
            ShotCounter = 255,
            Accel = new AccelVec {{ X = -1.0f, Y = 0.0f, Z = 1.0f }},
            Battery = 1.0f,
            Charging = true,
            Ammo = 200,
            Flags = 0xCAFE,
            LastShotDelta = 65535,
        }};
        wf.Values.TrySet(new byte[] {{ 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 }});
        ok &= Verify("weapon_full", wf, new byte[] {{ {hex_array_cs(v_weapon_full)} }});

        var woa = new WeaponStatus {{ ShotCounter = 1 }};
        woa.Values.TrySet(new byte[] {{ 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0 }});
        ok &= Verify("weapon_opt_a", woa, new byte[] {{ {hex_array_cs(v_weapon_opt_a)} }});

        ok &= Verify("pkt_ping", Packet.FromPing(), new byte[] {{ {hex_array_cs(v_pkt_ping)} }});
        ok &= Verify("pkt_boot",
            Packet.FromBoot(new BootloaderCommand {{ RequestId = 63, Failed = true, Cmd = Command.Erase, Param = 0x11 }}),
            new byte[] {{ {hex_array_cs(v_pkt_boot)} }});

        var sink = new KitchenSink
        {{
            S16 = -129, S32 = -100000, U32 = 0x123456u, U64 = 0x0102030405060708UL, S64 = -9876543210123L,
            F16 = (Half)(-3.5f), F32 = 1.25f, F64 = -42.5,
            U5 = 0.5f, S5 = -0.5f, U24 = 0.75f, S24 = -0.25f,
            OptArr = default(BistroRepeated<byte, KitchenSink.OptArrBuf>),
            OptPkt = Packet.FromPing(),
            I8 = -128, U1 = 1, U64Fixed = 0xFEEDFACECAFEBEEFUL, S64Fixed = long.MinValue,
            Dup = DuplicateTypes.FromChannel(12),
        }};
        sink.Raw.TrySet(new byte[] {{ 0xDE, 0xAD, 0xBE, 0xEF }});
        sink.FixedArr[0] = 1; sink.FixedArr[1] = 2; sink.FixedArr[2] = 3; sink.FixedArr[3] = 7;
        sink.SingleBounded.TryAdd(9);
        ok &= Verify("kitchen_sink", sink, new byte[] {{ {hex_array_cs(v_sink)} }});
        ok &= Verify("kitchen_sink_empty", default(KitchenSink), new byte[] {{ {hex_array_cs(v_sink_empty)} }});

        var ca = new CompoundArrays
        {{
            Nz = new NonZeroMessage {{ RequiredPkt = Packet.FromPing(), TagId = 77 }},
        }};
        ca.FixedVecs[0] = new AccelVec {{ X = -1.0f, Y = 0.0f, Z = 1.0f }};
        ca.FixedVecs[1] = new AccelVec {{ X = 0.0001f, Y = -0.0001f, Z = 0.0f }};
        ca.Cmds.TryAdd(new BootloaderCommand {{ RequestId = 3, Failed = true, Cmd = Command.Halt, Param = 9 }});
        ca.Cmds.TryAdd(new BootloaderCommand {{ RequestId = 4, Failed = false, Cmd = Command.Nop, Param = 0 }});
        ok &= Verify("compound_arrays", ca, new byte[] {{ {hex_array_cs(v_compound)} }});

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
            if not Path(env.get("XDG_RUNTIME_DIR", "")).is_dir():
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

        # Verify compiler semantic rules: enum must define 0, non-empty enum, direct-import visibility, 0-bit arrays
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
            'syntax = "bistro1"; package p; struct Empty {} struct S { Empty[4] arr; }',
            "cannot have 0 wire bits",
        )
        expect_compile_error(
            "transitive_import",
            'syntax = "bistro1"; package a; import "b.bistro"; struct A { c.Leaf x; }',
            "missing import 'c.bistro'",
            extra_files={
                "b.bistro": 'syntax = "bistro1"; package b; import "c.bistro"; struct B { c.Leaf y; }',
                "c.bistro": 'syntax = "bistro1"; package c; struct Leaf { uint8 v; }',
            },
        )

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

        # Verify default padding-minimizing field reordering vs --strict-order (identical wire output!)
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
             "--cpp-out", str(pad_reord), "--python-out", str(pad_py)],
            check=True,
        )
        subprocess.run(
            [sys.executable, str(repo / "tools" / "bistroc.py"), str(pad_schema),
             "--cpp-out", str(pad_strict), "--strict-order"],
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

        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
