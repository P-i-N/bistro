# bistro

**BISTRO** (*Bit-Stream Objects*) — A bit-packed serialization DSL and zero-allocation runtime for tiny payloads (1–15+ bytes) with matching schemas on both ends.

See [SPEC.md](SPEC.md) for the complete BISTRO v1 grammar, bitstream rules, zero-suppression algorithm, and canonical `SchemaHash` definition.

## BISTRO vs. Protobuf

BISTRO uses a Protobuf-inspired schema language, but optimizes for tight bit budgets over constrained links (BLE, sub-GHz/LoRa, CAN, UART) by dropping wire-level schema evolution:

| Aspect | Protobuf (proto3) | BISTRO (v1) |
| :--- | :--- | :--- |
| **Schema evolution** | Field numbers, wire types, unknown-field skipping on every message. | **Matching schemas on both ends** (no field numbers or wire tags). Verified out-of-band via a deterministic 32-bit `SchemaHash` over the canonical AST. |
| **Alignment & framing** | Byte-aligned; every populated field pays at least a 1-byte tag + payload (plus length prefixes on nested messages). | **Bit-packed LSB-first stream** with zero alignment padding between fields or nested objects. |
| **Default/zero omission** | Per-field tags omit zero scalars; nested submessages carry length prefixes. | Explicit **`struct`** (0 header bits, always inline) vs. **`message`** (1-bit header picking full Mode `0` or Mode `1` zero-suppression over fields with `>= 2` zero bits, 0-bit mask when `M == 1`, plus `len - 1` on masked bounded arrays). |
| **Numeric types** | Byte-oriented (`int32`/`64`, `float`, `double`); LEB128 varints (up to 10 bytes for 64-bit). | Arbitrary fixed bit-widths (`ubits1..64`, `sbits2..64`), normalized floats (`unorm2..24`, `snorm2..24`), `float16`, and **prefix varints** (`uint16`: 9/17b, `uint32`: 9..35b, `uint64`: 9..71b). |
| **Bounds & buffer sizes** | Unbounded in `.proto` (requires external `.options` sidecar for embedded fixed capacities). | Named `const` bounds, fixed (`T[N]`, `bytes[N]`), and bounded (`T[..Max]`, `bytes[..Max]`) lengths live directly in `.bistro`, giving exact compile-time `MaxBits` / `MaxBytes` for every type. No `string` type (use raw `bytes` or a full serializer for text). |
| **Sum types** | `oneof` (always nullable, shares parent field-number space). | Named **`union`** with $\lceil \log_2(K) \rceil$-bit tag and 0-bit unit variants; wrap in `optional` for nullable `oneof` semantics. |
| **Validation** | Permissive on unknown enums, non-canonical varints, and out-of-range values. | **Strict canonical wire format:** rejects out-of-range values on encode and rejects non-zero end padding, invalid enums, invalid tags, invalid lengths, and non-canonical varints on decode. |

## Quick start

Define your schema in `.bistro`:

```bistro
// sensor_node.bistro
syntax = "bistro1";
package sensor.node;

const MAX_RSSI_HIST = 16;

enum Mode : ubits3 {
  IDLE = 0; SLEEP = 1; SAMPLE = 2; CALIBRATE = 3;
  OTA = 4; RESET = 5; DIAGNOSTICS = 6;
}

struct ImuVec {
  snorm10 x;
  snorm10 y;
  snorm10 z;
}

message NodeCommand {
  ubits6 seq;
  bool ack_required;
  Mode mode;
  uint8 arg;
}

message TelemetryFrame {
  uint8 frame_id;
  optional ImuVec accel;
  unorm4 battery;
  float16 temp_c;
  ubits16 status_flags; // bit 0: charging, ...
  uint32 uptime_s;
  ubits4[..MAX_RSSI_HIST] rssi_hist;
}

union Packet {
  Heartbeat;
  NodeCommand cmd;
  TelemetryFrame telemetry;
}
```

Compile schemas with `tools/bistroc.py` (Python 3 standard library only, zero external dependencies):

```sh
python3 tools/bistroc.py sensor_node.bistro -I ./schemas --print-info --clang-format \
  --cpp-out gen/cpp \
  --csharp-out gen/cs \
  --python-out gen/py
```

## Wire format diagrams

All values are packed **LSB-first** into a continuous bitstream (bit 0 = `0x01`, bit 7 = `0x80`). Trailing unused bits in the final byte are zero-padded and strictly verified on decode.

### Bitstream & byte packing

```text
Stream order (bits written left to right):
  bit:   0   1   2   3   4   5   6   7  |  8   9  10  11  12  13  14  15
       +---+---+---+---+---+---+---+---+ +---+---+---+---+---+---+---+---+
       |b0 |b1 |b2 |b3 |b4 |b5 |b6 |b7 | |b8 |b9 |b10|b11|b12| 0 | 0 | 0 |
       +---+---+---+---+---+---+---+---+ +---+---+---+---+---+---+---+---+
       \_____________ Byte 0 __________/ \_______ Byte 1 (zero-padded) __/
        LSB                         MSB   LSB                         MSB
```

### `message` zero-suppression (`NodeCommand`)

`NodeCommand` has 3 maskable fields (`seq`, `mode`, `arg`); 1-bit `ack_required` (`bool`) is always inline because fields whose Mode `0` zero form is `<= 1` bit (`bool`, `optional T`, `T[..1]`, 0/1-bit structs) can never save bits by masking. The encoder selects Mode `1` iff `saved_bits > M` (or `mask == 0` when `M == 1`, where the 1-bit mask itself is omitted).

```text
Full (seq=5, ack_required=true, mode=SAMPLE(2), arg=0xA5) -> Mode 0, 19 bits (3 bytes):
+---+-------------+---+-------+-----------------+-----------+
| 0 |   101000    | 1 |  010  |    10100101     |   00000   |
+---+-------------+---+-------+-----------------+-----------+
 hdr    seq (6b)   ack  mode       arg (8b)       pad (5b)
 (0)    0b000101   (1)  (2)         0xA5
Wire bytes: [ 0x8A, 0x2A, 0x05 ]

Sparse (seq=5, ack_required=false, mode=SAMPLE(2), arg=0) -> Mode 1, 14 bits (2 bytes):
+---+-------+-------------+---+-------+-----+
| 1 | 1 1 0 |   101000    | 0 |  010  | 00  |   (arg omitted -> mask bit 2 = 0)
+---+-------+-------------+---+-------+-----+
 hdr  mask      seq (6b)   ack  mode    pad
 (1)  s m a                (0)  (2)    (2b)
Wire bytes: [ 0x57, 0x10 ]
```

### Prefix varints (`uint16`, `uint32`, `uint64`) & ZigZag (`int16`, `int32`, `int64`)

A unary prefix (`k` one-bits + terminating `0` unless `k == B - 1`) selects the payload byte count `n = k + 1`, followed immediately by `8 * n` LSB-first value bits. Signed varints apply ZigZag `((v << 1) ^ (v >> (W - 1)))` first.

```text
uint32 / int32 (B = 4 bytes, 9..35 bits):

  1 byte  (0..255 / -128..127):     [ 0 ][   8 value bits   ]                   =  9 bits
  2 bytes (256..65535):             [ 1 0 ][       16 value bits       ]        = 18 bits
  3 bytes (65536..16777215):        [ 1 1 0 ][         24 value bits          ] = 27 bits
  4 bytes (16777216..4294967295):   [ 1 1 1 ][           32 value bits        ] = 35 bits
```

### `struct`, `optional`, bounded arrays, and `union`

```text
struct ImuVec (0 header bits, always inline = 30 bits):
+------------------+------------------+------------------+
|   snorm10 x      |   snorm10 y      |   snorm10 z      |
+------------------+------------------+------------------+
      10 bits            10 bits            10 bits

optional T (always inline, non-maskable since None is already 1 bit):
  None: [ 0 ]
  Some: [ 1 ][ encoded T ... ]

Bounded array ubits4[..16] (17 possible lengths 0..16):
  Mode 0 / struct / optional:        [ len (5b: 0..16) ][ e0 (4b) ] ... [ eN-1 (4b) ]
  Mode 1 (non-optional, Max>=2, N>=1): [ len-1 (4b: 0..15) ][ e0 (4b) ] ... [ eN-1 (4b) ]  (saves 1 bit)

union Packet (3 variants -> ceil(log2(3)) = 2-bit tag):
  Heartbeat (unit):  [ 00 ][ 000000 pad ]                                  -> 2 bits  [ 0x00 ]
  cmd (sparse):      [ 10 ][ 14-bit NodeCommand (Mode 1) ]                 -> 16 bits [ 0x5D, 0x41 ]
  telemetry:         [ 01 ][ TelemetryFrame ... ]
```

## C++23 (`src/bistro/`)

Header-only, zero heap, no exceptions, no RTTI, no static constructors (`-std=c++23 -fno-exceptions -fno-rtti -Wall -Wextra -Werror -Wsign-conversion`). Uses a compact `constexpr` ROM-table interpreter with automatic per-type compile-time feature pruning (~1.1 KB Flash for a single command on Arm Cortex-M4F; define `BISTRO_FEATURES` to share a single engine instantiation across many types). By default, `bistroc` reorders struct members by descending alignment to eliminate internal padding without affecting wire order; pass `--strict-order` to preserve `.bistro` declaration order.

```cpp
#include "sensor_node.bistro.hpp"

#include <array>
#include <span>

bool round_trip()
{
	using namespace sensor::node;

	std::array<uint8_t, bistro::traits<NodeCommand>::max_bytes> wire{};

	const NodeCommand tx{
		.seq = 5,
		.ack_required = true,
		.mode = Mode::SAMPLE,
		.arg = 0xA5u,
	};

	const auto written = bistro::encode( tx, wire ); // std::expected<size_t, bistro::error>
	if ( !written )
		return false;

	NodeCommand rx{};
	const auto read = bistro::decode( std::span<const uint8_t>( wire ).first( *written ), rx );
	return read && *read == *written && rx == tx;
}
```

Generated unions inherit directly from `bistro::union_of`, provide `make_<variant>` factories, and support exhaustive compile-time-checked `bistro::match` (including `bistro::otherwise_t` fallback arms):

```cpp
const Packet packet = Packet::make_cmd( NodeCommand{ .seq = 1, .mode = Mode::SAMPLE, .arg = 42 } );

const uint8_t value = bistro::match(
	packet,
	[]( bistro::union_tag<Packet::Tag::Heartbeat> ) { return uint8_t{ 0 }; },
	[]( const NodeCommand& c ) { return c.arg; },
	[]( const TelemetryFrame& t ) { return t.frame_id; } );
```

### C++ integration

* **CMake:** `add_subdirectory(bistro)` (or `FetchContent` / `find_package(bistro CONFIG)`), `target_link_libraries(app PRIVATE bistro::bistro)`, and `bistro_generate_cpp(TARGET app SCHEMAS sensor_node.bistro)`.
* **Header-only:** add `src/` to your include path and compile with `-std=c++23`.

## C# (.NET 8+, `src/Bistro.NET/`)

Zero-allocation runtime (`namespace Bistro`) using `Span<byte>`, `ReadOnlySpan<byte>`, `Half`, overlapped explicit-layout unions, value-semantic `IEquatable<T>`, and `[InlineArray]` buffers with zero managed heap allocations during encode/decode.

```csharp
using System;
using Sensor.Node;
using Bistro;

Span<byte> wire = stackalloc byte[NodeCommand.MaxBytes];

var tx = new NodeCommand
{
    Seq = 5,
    AckRequired = true,
    Mode = Mode.Sample,
    Arg = 0xA5,
};

if (tx.Encode(wire, out int written) != BistroError.Ok)
    return;

if (NodeCommand.Decode(wire[..written], out var rx, out int read) == BistroError.Ok)
{
    // rx == tx
}
```

Reference `src/Bistro.NET/Bistro.NET.csproj` from your project (defaults to `net8.0`; override with `-p:BistroTargetFramework=net10.0` if needed).

## Repository layout

```text
src/
  bistro/           Header-only C++23 runtime (<bistro/bistro.hpp>)
  Bistro.NET/       Zero-allocation C# (.NET 8+) runtime (namespace Bistro)
tools/
  bistroc.py                   Zero-dependency BISTRO v1 compiler CLI
  bistroc_generator_cpp.py     C++23 aggregate + traits generator
  bistroc_generator_csharp.py  C# (.NET 8+) generator
  bistroc_generator_python.py  Python 3.11+ reference generator
tests/
  schemas/          Shared .bistro test schemas
  compile_fail/     Compile-time static_assert tests
  Bistro.NET.Tests/ C# runtime & zero-allocation tests
  test_wire_compat.py Cross-language Python <-> C++23 <-> C# wire checks
```

## Build & test

### C++23 & cross-language wire compatibility

```sh
cmake -S . -B .build
cmake --build .build
ctest --test-dir .build --output-on-failure
```

With sanitizers (`ASan` + `UBSan`):

```sh
cmake -S . -B .build-san -DBISTRO_SANITIZE=ON
cmake --build .build-san
ctest --test-dir .build-san --output-on-failure
```

When `arm-none-eabi-g++` is on `PATH`, CTest also compiles all C++ test targets for Arm Cortex-M4 (`-Os -mthumb -fno-exceptions -fno-rtti`) and verifies zero startup constructors. When `dotnet` is on `PATH`, `wire_compat` verifies bit-for-bit wire identity across Python, C++23, and C#.

### C# tests

```sh
python3 tools/bistroc.py tests/schemas/commands.bistro -I tests/schemas --csharp-out tests/Bistro.NET.Tests/generated
dotnet run --project tests/Bistro.NET.Tests/Bistro.NET.Tests.csproj -c Release
```

## License

BSD 3-Clause. See [LICENSE](LICENSE).
