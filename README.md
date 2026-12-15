# BISTRO

**Bit-Stream Objects** — a bit-packed serialization DSL and zero-allocation codec for constrained links (BLE, CAN, LoRa, sub-GHz, UART) where both ends share a schema.

Write one `.bistro` schema. Compile it with a single zero-dependency Python script into bit-identical, strict codecs for **C++23**, **C# (.NET 8+)**, **JavaScript (ESM)**, and **Python 3.11+**.

* **2.6x–3.7x smaller than Protobuf** (and 9x–31x smaller than minified JSON) on real command and telemetry packets.
* **Compile-time bit & byte bounds (`MaxBits <= 2032` / `MaxBytes <= 254`)** for every type — fits a 1-byte length prefix or a single 254-byte COBS block (`<= 256` B framed), with exact stack buffers and zero heap activity.
* **Adaptive zero-suppression** — `message` (`<= 32` named fields, native 32-bit `uint32_t` mask) automatically picks Mode `0` (full) or Mode `1` (presence mask, 0-bit mask when `M == 1`, `len - 1` on masked arrays) per packet to emit whichever is strictly shorter (stream-position-aware when `align` is present); individual fields can also opt into 1-bit `sparse` zero flags.
* **Strict wire validation** — rejects out-of-range values on encode (unless `clamped` or `truncated`) and non-zero padding/reserved/align bits, mismatched `bit`/`byte` wire constants (`InvalidConstant`), invalid enums, invalid flags, invalid tags, invalid lengths, invalid UTF-8/ASCII, and overlong varints on decode.
* **Tiny embedded footprint** — C++23 runtime is header-only (`-fno-exceptions -fno-rtti`), emits zero static constructors, and compiles to ~1.5 KB Flash for a single command (`encode` + `decode`, ~0.8 KB single-direction) on Arm Cortex-M4F / Cortex-M0+.

See [SPEC.md](SPEC.md) for the complete BISTRO v1 grammar, wire encoding rules, and canonical `SchemaHash` specification, or try the **[Live Playground](https://p-i-n.github.io/bistro/)** directly in your browser.

---

## Wire Size: BISTRO vs. Protobuf vs. JSON

On the `sensor.node.Packet` schema below, BISTRO keeps a full command inside a single **8-byte CAN 2.0 frame** (3 B vs. Protobuf's 11 B) and an active IMU + RSSI telemetry frame inside a single **20-byte BLE 4.x ATT notification** (14 B vs. Protobuf's 37 B):

![Wire payload size comparison: BISTRO v1 vs Protobuf proto3 vs minified JSON](docs/size_comparison.svg)

| Payload (`sensor.node.Packet`) | BISTRO v1 | Protobuf (proto3) | JSON (minified) | BISTRO Wire Bytes |
| :--- | ---: | ---: | ---: | :--- |
| **Heartbeat** (unit variant) | **1 B** (2b) | 2 B (2.0x) | 16 B (16x) | `00` |
| **Sparse `NodeCommand`** (`arg = 0`) | **2 B** (16b) | 6 B (3.0x) | 62 B (31x) | `5D 41` |
| **Full `NodeCommand`** | **3 B** (21b) | 11 B (3.7x) | 63 B (21x) | `29 AA 14` |
| **Active `TelemetryFrame`** (IMU + 4 RSSI) | **14 B** (108b) | 37 B (2.6x) | 150 B (10.7x) | `52 09 30 00 FF 31 78 53 00 00 5A C2 EB 0F` |
| **Full `TelemetryFrame`** (IMU + 16 RSSI) | **22 B** (175b) | 57 B (2.6x) | 193 B (8.8x) | `FA 0F 30 20 FF 39 84 D3 ...` |

---

## Interactive Playground

Try it live at **[p-i-n.github.io/bistro](https://p-i-n.github.io/bistro/)**, or open [`tools/playground.html`](tools/playground.html) directly in any browser (single self-contained HTML file, works offline, zero build step) to edit `.bistro` schemas live, encode JavaScript instances, decode raw hex captures, compare `Auto` vs. `Force Mode 0`, and inspect every bit and zero-suppression mask interactively:

[![BISTRO interactive bit-stream playground](docs/playground.png)](https://p-i-n.github.io/bistro/)

---

## BISTRO vs. Protobuf

BISTRO uses a Protobuf-inspired schema syntax, but trades wire-level schema evolution for tight, predictable bit budgets:

| Aspect | Protobuf (proto3) | BISTRO (v1) |
| :--- | :--- | :--- |
| **Schema matching** | Per-field tags, wire types, and unknown-field skipping on every message. | **Matching schemas on both ends** (no field numbers or wire tags). Verified out-of-band via a deterministic 32-bit `SchemaHash` over the canonical AST. |
| **Alignment & framing** | Byte-aligned; every populated field pays at least a 1-byte tag + payload (plus length prefixes on nested messages). | **Bit-packed LSB-first stream** (`MaxBytes <= 254`) with zero alignment padding; fits single-block COBS (`<= 256` B framed) or a 1-byte length header. |
| **Zero omission** | Per-field tags omit zero scalars; nested messages pay length prefixes. | Explicit **`struct`** (0 header bits, `<= 32` fields) vs. **`message`** (1-bit header + `<= 32`-bit mask choosing full Mode `0` or masked Mode `1` only when strictly shorter), plus **`sparse`** 1-bit zero flags. |
| **Numeric & text types** | Byte-oriented (`int32`/`64`, `float`, `double`); LEB128 varints (up to 10 B for 64-bit). | Fixed bit-widths (`ubits1..64`, `sbits2..64`), bounded integers (`int<min, max>`), quantized floats (`qnorm2..24<min, max>`, `fixed<min, max, step>`), bitmask `flags`, `float16`, **Bounded LEB128** (`uint16`: 8/16/18b, `uint32`: 8..36b, `uint64`: 8..72b), UTF-8 `string`, and 7-bit printable `ascii` (with `[N]`/`[..Max]` sized in UTF-8 bytes). |
| **Bounds & modifiers** | Unbounded in `.proto` (needs external `.options` sidecar for embedded capacities). | Named `const` bounds (decimal, `0x` hex, `0b` binary), C-style fixed (`T items[N]`) and bounded (`T items[..Max]`) lengths (`1..254`), `reserved N` / `align A` / constant wire `bit b0, ...` & `byte v0, ...` directives, field modifiers `optional`, `sparse`, `clamped`, `truncated`, and parenthesized element modifiers (`(optional T) items[..Max]`, `optional (optional sparse T) items[..Max]`, `MaxBits <= 2032`). |
| **Sum types** | `oneof` (always nullable, shares parent tag space). | Named **`union`** (`1..255` variants) with $\lceil \log_2(K) \rceil$-bit tag and 0-bit unit variants; wrap in `optional` for nullable semantics. |
| **Validation** | Permissive on unknown enums, non-canonical varints, and out-of-range values. | **Strict validation with permissive Mode 1/`sparse` decode:** rejects out-of-range values on encode (or applies `clamped`/`truncated`) and rejects non-zero padding/reserved/align bits, mismatched `bit`/`byte` constants, invalid enums/flags/tags/lengths/UTF-8, and overlong LEB128 on decode. |

---

## Quick Start

Define your protocol in a `.bistro` file:

```bistro
// sensor_node.bistro
syntax = "bistro1";
package sensor.node;

const MAX_RSSI_HIST = 16;

enum Mode : ubits3 {
  IDLE = 0; SLEEP = 1; SAMPLE = 2; CALIBRATE = 3;
  OTA = 4; RESET = 5; DIAGNOSTICS = 6;
}

flags StatusFlags : uint8 {
  CHARGING = 0;
  LOW_BATT = 1;
  GPS_LOCK = 2;
  FAULT = 3;
}

struct ImuVec {
  qnorm10<-1.0, 1.0> x;
  qnorm10<-1.0, 1.0> y;
  qnorm10<-1.0, 1.0> z;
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
  qnorm4<0.0, 1.0> battery;
  fixed<-40.0, 85.0, 0.25> temp_c;
  StatusFlags status;
  uint32 uptime_s;
  truncated ubits4 rssi_hist[..MAX_RSSI_HIST];
  clamped ascii label[..12];
}

union Packet {
  Heartbeat;
  NodeCommand cmd;
  TelemetryFrame telemetry;
}
```

Compile to any combination of target languages with `tools/bistroc.py` (Python 3 standard library only):

```sh
python3 tools/bistroc.py sensor_node.bistro -I ./schemas --print-info --clang-format \
  --cpp-out gen/cpp \
  --csharp-out gen/cs \
  --js-out gen/js \
  --python-out gen/py
```

---

## Wire Format at a Glance

All values are packed **LSB-first** into a continuous bitstream (bit 0 = `0x01`, bit 7 = `0x80`). Trailing unused bits in the final byte are zero-padded and strictly verified on decode.

### Adaptive `message` zero-suppression

In `NodeCommand`, `seq` (6b), `mode` (3b), and `arg` (8b) are maskable (`M = 3`), while 1-bit `ack_required` (`bool`) stays inline because masking a 1-bit zero form can never save bits. The encoder chooses Mode `1` only when `saved_bits > M` (or `mask == 0` when `M == 1`, omitting the mask bit altogether):

![Adaptive zero-suppression bit layout for NodeCommand](docs/bit_layout.svg)

### Bounded LEB128 varints & containers

```text
Bounded LEB128 (uint32 / int32, 4 max data chunks + 4-bit tail, 8..36 bits; signed uses ZigZag):
  1 chunk  (0..127 / -64..63):        [ 0 | 7b ]                                      =  8 bits
  2 chunks (128..16383):              [ 1 | 7b ][ 0 | 7b ]                            = 16 bits
  3 chunks (16384..2097151):          [ 1 | 7b ][ 1 | 7b ][ 0 | 7b ]                  = 24 bits
  4 chunks (2097152..268435455):      [ 1 | 7b ][ 1 | 7b ][ 1 | 7b ][ 0 | 7b ]        = 32 bits
  5 chunks (268435456..4294967295):   [ 1 | 7b ][ 1 | 7b ][ 1 | 7b ][ 1 | 7b ][ 4b ]  = 36 bits

optional T (1-bit field presence flag):
  None: [ 0 ]
  Some: [ 1 ][ encoded T ... ]

sparse T / sparse T[..Max] (1-bit per-element zero flag):
  scalar T zero:     [ 0 ]     scalar T non-zero:  [ 1 ][ encoded T ]
  array element i=0: [ 0 ]     element i != 0:     [ 1 ][ encoded elem_i ]

(optional T)[..Max] / optional (optional sparse T)[..Max] (per-element presence & sparse zero):
  elem None:         [ 0 ]     elem Some(0):       [ 1 ][ 0 ]     elem Some(x!=0): [ 1 ][ 1 ][ encoded x ]

Bounded array ubits4 rssi_hist[..16] (17 possible lengths 0..16):
  Mode 0 / struct / optional:       [ len   (5b: 0..16) ][ e0 (4b) ] ... [ eN-1 ]
  Mode 1 (mask = 1, Max >= 2):      [ len-1 (4b: 0..15) ][ e0 (4b) ] ... [ eN-1 ]   (saves 1 bit)

union Packet (3 variants -> ceil(log2(3)) = 2-bit tag):
  Heartbeat (unit):  [ 00 ][ 000000 pad ]                                           -> 2 bits  [ 0x00 ]
  cmd (sparse):      [ 10 ][ 14-bit NodeCommand (Mode 1) ]                          -> 16 bits [ 0x5D, 0x41 ]
  telemetry:         [ 01 ][ TelemetryFrame ... ]

Constant wire directives (protocol interop / sync words, strictly verified on decode):
  struct Frame { byte 0xAA, 0b0101_0101; bit 1; reserved 7; NodeCommand cmd; }
  -> [ 0xAA ][ 0x55 ][ 0x01 ][ NodeCommand ... ]
```

---

## Language Bindings

### C++23 (`src/bistro/`)

Header-only, little-endian, zero heap, no exceptions, no RTTI, no static constructors (`-std=c++23 -fno-exceptions -fno-rtti -Wall -Wextra -Werror -Wsign-conversion`). Uses a compact 8-byte `constexpr` ROM-table interpreter with automatic per-type feature pruning (~1.5 KB Flash for a single command `encode` + `decode`, or ~0.8 KB single-direction on Arm Cortex-M4F / Cortex-M0+; define `BISTRO_FEATURES` to share one engine instantiation across many types). By default, `bistroc` preserves `.bistro` field declaration order so C++23 designated initializers match the schema directly; pass `--pack-layout` to reorder host struct fields by descending alignment for minimal RAM padding without affecting wire order.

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

Unions inherit from `bistro::union_of`, provide `make_<variant>` factories, and support compile-time exhaustive `bistro::match` (with optional `bistro::otherwise_t` fallback arms):

```cpp
const Packet packet = Packet::make_cmd( NodeCommand{ .seq = 1, .mode = Mode::SAMPLE, .arg = 42 } );

const uint8_t value = bistro::match(
	packet,
	[]( bistro::union_tag<Packet::Tag::Heartbeat> ) { return uint8_t{ 0 }; },
	[]( const NodeCommand& c ) { return c.arg; },
	[]( const TelemetryFrame& t ) { return t.frame_id; } );
```

**CMake integration:** `add_subdirectory(bistro)` (or `FetchContent` / `find_package(bistro CONFIG)`), `target_link_libraries(app PRIVATE bistro::bistro)`, and `bistro_generate_cpp(TARGET app SCHEMAS sensor_node.bistro)`. Or simply add `src/` to your include path with `-std=c++23`.

### C# (.NET 8+, `src/Bistro.NET/`)

Zero-allocation runtime (`namespace Bistro`) using `Span<byte>`, `ReadOnlySpan<byte>`, `Half`, overlapped explicit-layout unions, `NaN`-reflexive value-semantic `IEquatable<T>` + `GetHashCode`, and `[InlineArray]` buffers with zero managed heap allocations during encode/decode.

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

Reference `src/Bistro.NET/Bistro.NET.csproj` (defaults to `net8.0`; override with `-p:BistroTargetFramework=net10.0` if needed).

### JavaScript (ES Modules, `--js-out`)

Zero-dependency ES modules (`bistro_runtime.js` + `<schema>.bistro.js`) for browsers, Node.js, Deno, and Bun using `Uint8Array`, `DataView`, `BigInt` for integers outside safe range and `>= 32`-bit `flags`, and strict `SPEC.md` validation.

```js
import { Mode, NodeCommand } from "./gen/js/sensor_node.bistro.js";

const tx = new NodeCommand({
  seq: 5,
  ack_required: true,
  mode: Mode.SAMPLE,
  arg: 0xA5,
});

const wire = tx.encode(); // Uint8Array
const { value: rx, bytesRead } = NodeCommand.decode(wire);
```

### Python 3.11+ (`--python-out`)

Self-contained `@dataclass` + `IntEnum` modules (`bistro_runtime.py` + `<schema>_bistro.py`) with zero external dependencies, ideal for tooling, HIL test benches, and protocol scripting.

```python
from sensor_node_bistro import Mode, NodeCommand

tx = NodeCommand(seq=5, ack_required=True, mode=Mode.SAMPLE, arg=0xA5)
wire = tx.encode()  # bytes
rx, bytes_read = NodeCommand.decode(wire)
```

---

## Repository Layout

```text
src/
  bistro/           Header-only C++23 runtime (<bistro/bistro.hpp>)
  Bistro.NET/       Zero-allocation C# (.NET 8+) runtime (namespace Bistro)
tools/
  bistroc.py                   Zero-dependency BISTRO v1 compiler CLI
  bistroc_generator_cpp.py     C++23 aggregate + traits generator
  bistroc_generator_csharp.py  C# (.NET 8+) generator
  bistroc_generator_js.py      JavaScript (ES module) generator
  bistroc_generator_python.py  Python 3.11+ reference generator
  playground.html              Self-contained interactive schema & bitstream inspector
docs/
  size_comparison.svg          Wire payload size comparison chart
  bit_layout.svg               Adaptive zero-suppression bit layout diagram
  playground.png               Playground screenshot
tests/
  schemas/          Shared .bistro test schemas
  compile_fail/     Compile-time static_assert tests
  Bistro.NET.Tests/ C# runtime & zero-allocation tests
  test_wire_compat.py Cross-language Python <-> C++23 <-> C# <-> JS wire checks
```

---

## Build & Test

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

When `arm-none-eabi-g++` is on `PATH`, CTest also compiles all C++ test targets for Arm Cortex-M4 (`-Os -mthumb -fno-exceptions -fno-rtti`) and verifies zero startup constructors. When `dotnet` or `node` are on `PATH`, `wire_compat` verifies bit-for-bit wire identity across Python, C++23, C#, and JavaScript (including all 65,536 `float16` bit patterns).

### C# tests

```sh
python3 tools/bistroc.py tests/schemas/commands.bistro -I tests/schemas --csharp-out tests/Bistro.NET.Tests/generated
dotnet run --project tests/Bistro.NET.Tests/Bistro.NET.Tests.csproj -c Release
```

## License

BSD 3-Clause. See [LICENSE](LICENSE).
