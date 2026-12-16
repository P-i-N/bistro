# BISTRO

**Bit-Stream Objects** — a bit-packed serialization DSL and zero-allocation codec for constrained links (BLE, CAN, LoRa, sub-GHz, UART) where both ends share a schema.

Write one `.bistro` schema. Compile it with a single zero-dependency Python script into bit-identical, strict codecs for **C++23**, **C# (.NET 8+)**, **JavaScript (ESM)**, and **Python 3.11+**.

* **Bit-level density** — sub-byte integers (`ubits1..64`, `sbits2..64`), offset-encoded ranges (`int<min, max>`), quantized floats (`qnorm`, `fixed`), Bounded LEB128 varints, and zero-overhead `struct`s pack real command and telemetry frames into single CAN, BLE, or LoRa packets.
* **Compile-time bit & byte bounds (`MaxBits <= 2032` / `MaxBytes <= 254`)** for every type — fits a 1-byte length prefix or a single 254-byte COBS block (`<= 256` B framed), with exact stack buffers and zero heap activity.
* **Adaptive zero-suppression** — `message` (`<= 32` named fields, native 32-bit `uint32_t` mask) automatically picks Mode `0` (full) or Mode `1` (presence mask, 0-bit mask when `M == 1`, `len - 1` on masked arrays) per packet to emit whichever is strictly shorter (stream-position-aware when `align` is present); individual fields or array elements can also opt into 1-bit `sparse` zero flags.
* **Strict wire validation** — rejects out-of-range values on encode (unless `clamped`) and non-zero padding/reserved/align bits, mismatched `bit`/`byte` wire constants (`InvalidConstant`), invalid enums, invalid flags, invalid tags, invalid lengths, invalid UTF-8, and overlong varints on decode.
* **Tiny embedded footprint** — C++23 runtime is header-only (`-fno-exceptions -fno-rtti`), emits zero static constructors, and compiles to ~1.5 KB Flash for a single command (`encode` + `decode`, ~0.8 KB single-direction) on Arm Cortex-M4F / Cortex-M0+.

Start with [TUTORIAL.md](TUTORIAL.md) for a ground-up walkthrough of every feature, see [SPEC.md](SPEC.md) for the complete BISTRO v1 grammar and wire rules, or try the **[Live Playground](https://p-i-n.github.io/bistro/)** in your browser.

---

## Quick Start

Define your protocol in a `.bistro` file:

```bistro
// sensor_node.bistro
syntax = "bistro1";
package sensor.node;

const HISTORY_LEN = 16;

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

message TelemetryFrame {
  ubits10 frame_id;
  optional ImuVec accel;
  qnorm4<0.0, 1.0> battery;
  fixed<-40.0, 85.0, 0.25> temp_c;
  StatusFlags status;
  uint32 uptime_s;
  sbits7 rssi_hist[..HISTORY_LEN];
  sparse int16 mem_allocs[..HISTORY_LEN];
  align 8;
  reserved 16;
}
```

Compile to any combination of target languages with `tools/bistroc.py` (Python 3 standard library only):

```sh
python3 tools/bistroc.py sensor_node.bistro -I ./schemas --print-info --clang-format \
  --cpp-out gen/cpp \
  --csharp-out gen/cs \
  --js-out gen/js \
  --python-out gen/py \
  --markdown-out gen/docs
```

For a step-by-step introduction covering every type, modifier, wire directive, and idiom, see [TUTORIAL.md](TUTORIAL.md).

---

## Protocol Comparison

BISTRO uses a Protobuf-inspired schema syntax, trading wire-level schema evolution for tight, predictable bit budgets alongside other embedded binary protocols:

| Aspect | BISTRO (v1) | Protobuf (`nanopb`) | ASN.1 (UPER) | `bitproto` | Cyphal DSDL |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Wire alignment** | Bit-packed, LSB-first, 0 padding (explicit `align`/`reserved` optional) | Byte-aligned; 1+ B tag per populated field + nested length prefixes | Bit-packed, MSB-first (Unaligned PER) | Bit-packed, LSB-first, fixed-size frames | Bit-packed, LSB-first (explicit `voidN` padding) |
| **Schema matching & evolution** | Matching schemas on both ends (no field numbers); verified out-of-band via deterministic 32-bit `SchemaHash` over canonical AST | Per-field tags and unknown-field skipping on every message | Extension markers (`...`) with bit-level extension flags and open types | Matching schemas by default; optional extensible mode adds 2-byte size prefixes | Matching major version; delimited `@extent` types for minor evolution |
| **Zero suppression & sparsity** | Explicit `struct` (0 header bits) vs. adaptive `message` (1-bit header + `<= 32`-bit mask emitted only when strictly shorter), plus `optional` and per-element `sparse` 1-bit zero flags | Zero scalars omitted implicitly by skipping their tags (still pays tags on every non-zero field) | Static `OPTIONAL`/`DEFAULT` presence bitmap per `SEQUENCE` (always sent) | None (fixed-width bit layout; all fields always sent) | None (fixed scalar offsets; variable arrays carry length prefix) |
| **Bit-widths, ranges & quantization** | `ubits1..64`, `sbits2..64`, `int<min, max>`, `qnorm2..24<min, max>`, `fixed<min, max, step>`, `float16`/`32`/`64`, Bounded LEB128 (`uint16..64`/`int16..64`), `flags`, UTF-8 `string` | Byte-oriented `int32`/`64`, ZigZag `sint32`/`64`, `float`/`double` (no sub-byte ints or quantization) | Arbitrary `INTEGER (min..max)` in $\lceil \log_2(\text{span}+1) \rceil$ bits, `BIT STRING` (`REAL` is complex/rarely bit-packed) | `uint1..64`, `int1..64`, `bool`, `byte`, `enum` (no range-offset ints, varints, or quantized floats) | `uint1..64`, `int2..64`, `float16`/`32`/`64` (no range-offset ints, varints, or `qnorm`/`fixed`) |
| **Bounds & memory model** | Always bounded in schema (`MaxBytes <= 254` / `MaxBits <= 2032`, fits single COBS block); exact stack buffers, zero heap | Unbounded in `.proto`; requires external `.options` sidecar for static capacities | Bounded only when `SIZE(...)` constraints are specified; C/C++ codecs often need heap/arena | Always statically bounded; fixed stack buffers, zero heap | Always statically bounded (`@extent` / max bits); zero-heap C/C++ (`Nunavut`) |
| **Sum types** | Named `union` (`1..255` variants) with $\lceil \log_2(K) \rceil$-bit tag and 0-bit unit variants | `oneof` (always nullable, shares parent tag space) | `CHOICE` with $\lceil \log_2(K) \rceil$-bit index | Not built in (manual tag + struct) | `@union` with $\lceil \log_2(K) \rceil$-bit tag |
| **Wire validation** | Strict on encode & decode (range checks or explicit `clamped`, zero padding/reserved/align, `bit`/`byte` constants, enums, flags, tags, lengths, UTF-8, canonical varints) | Permissive (accepts unknown enums, non-canonical varints, duplicate fields) | Strict constraint checks when enabled; complex spec & corner cases | Minimal (truncates/masks bit widths; no range, enum, or padding validation) | Saturates or truncates on encode; permissive on unknown/unused values on decode |
| **Toolchain & targets** | Single zero-dependency Python compiler → C++23, C#, JS, Python + VS Code LSP & offline playground | `protoc` + `nanopb` plugin; broad ecosystem | Specialized compilers (`asn1c`, `asn1scc`, commercial tools) | Go compiler binary → C, Go, Python | `Nunavut` (Python/Jinja2) → C, C++, Python (coupled to Cyphal) |

---

## Wire Format

All values are packed **LSB-first** into a continuous bitstream (bit 0 = `0x01`, bit 7 = `0x80`) with zero implicit padding between fields or nested types. Trailing unused bits in the final byte are zero-padded and strictly verified on decode (`InvalidPadding`). Every top-level composite type is statically capped at `MaxBits <= 2032` (`MaxBytes <= 254`), fitting a 1-byte length prefix or a single 254-byte COBS block.

### Types, Modifiers & Directives

* **Integers & bitfields:** `bool` (1b), fixed-width `ubits1..64` / `sbits2..64` (`uint8`/`int8` alias `ubits8`/`sbits8`), offset-encoded `int<min, max>` in $\lceil \log_2(\text{max} - \text{min} + 1) \rceil$ bits, and **Bounded LEB128** varints `uint16`/`32`/`64` & ZigZag `int16`/`32`/`64` (final chunk omits the continuation bit).
* **Floats & quantization:** IEEE 754 `float16` (16b), `float` (32b), `double` (64b); normalized `qnorm2..24<min, max>` (symmetric signed when `min == -max`, unsigned otherwise); and exact-step `fixed<min, max, step>` in $\lceil \log_2((\text{max} - \text{min}) / \text{step} + 1) \rceil$ bits.
* **Enums, flags & text:** `enum : T` (validates defined values, must define `0`), `flags : ubitsW` (bit-index bitmask, validates `valid_mask`), `bytes[N]`/`[..Max]`, and UTF-8 `string[N]`/`[..Max]` (`1..254` bytes).
* **Composites:** `struct` (0 header bits, `<= 32` fields), `message` (adaptive zero-suppression, `<= 32` fields), `union` (`1..255` variants with $\lceil \log_2(K) \rceil$-bit tag and 0-bit unit variants), fixed `T[N]` and bounded `T[..Max]` arrays, and compile-time `const` bounds (`decimal`, `0x`, `0b`).
* **Modifiers:**
  * `optional` — 1-bit presence flag (`0` = absent, `1` + value = present).
  * `sparse` — per-element 1-bit zero flag (`0` = zero, `1` + value = non-zero) on scalars or array elements whose base zero form is `>= 2` bits.
  * `clamped` — clamps out-of-range values to type bounds on encode instead of returning `OutOfRange`.
  * **Parenthesized element modifiers** — on `T[N]` / `T[..Max]` arrays, `array_mods (elem_mods T) name[...]` separates container-level (`optional`) from per-element (`optional`, `sparse`, `clamped`) modifiers, e.g. `(optional ubits7) samples[..8];` or `optional (optional sparse ubits7) readings[..8];` (`0` = absent, `10` = `Some(0)`, `11` + `T` = `Some(x)`).
* **Wire directives** (emit no host fields, allowed inside `struct` and `message`, `<= 64` total members):
  * `reserved N;` (`1..64`) — `N` zero bits, verified zero on decode (`InvalidPadding`).
  * `align A;` (`2, 4, 8, 16, 32, 64`) — pads with `0` bits to the next `A`-bit boundary relative to packet start, verified zero on decode.
  * `bit b0, b1, ...;` / `byte v0, v1, ...;` — fixed constant bits/bytes (literals or `const`s) for sync words and hardware/protocol framing, strictly verified on decode (`InvalidConstant`).

### Adaptive `message` Zero-Suppression

A `struct` always writes every member with 0 header bits. A `message` adds a 1-bit **mode header** whenever it has `M >= 1` **maskable** fields (fields that can be zero and whose Mode `0` zero form is `>= 2` bits; `bool`, `ubits1`, `optional T`, scalar `sparse T`, `T[..1]`, and wire directives stay inline because masking a 0/1-bit zero form can never save bits):

* **Mode `0` (Full):** `0` bit followed by all members in declaration order.
* **Mode `1` (Masked):** `1` bit + `M`-bit presence mask (omitted when `M == 1`, since the single maskable field is implicitly zero), then non-maskable members inline and only the maskable fields whose mask bit is `1`. Masked bounded arrays (`Max >= 2`) encode `len - 1` in $\lceil \log_2(\text{Max}) \rceil$ bits (saving 1 bit whenever `Max` is a power of 2).

The encoder measures both modes (accounting for exact stream bit positions when `align` is present) and emits **Mode `1` iff it is strictly shorter than Mode `0`**. Decoders accept any well-formed Mode `0` or Mode `1` stream without rejecting suboptimal mode selection.

Example (`message NodeCommand { ubits6 seq; bool ack; ubits3 mode; uint8 arg; }` — `ack` is inline; `M = 3` maskable fields: `seq`, `mode`, `arg`):

```text
Full   (seq=5, ack=true,  mode=2, arg=0xA5):  Mode 0 = 19b vs Mode 1 = 22b -> Mode 0 (3 B: 8A 2A 05)
  [ 0 (hdr) ][ seq: 6b ][ ack: 1b ][ mode: 3b ][ arg: 8b ][ 5b zero pad ]

Sparse (seq=5, ack=false, mode=2, arg=0):     Mode 0 = 19b vs Mode 1 = 14b -> Mode 1 (2 B: 57 10)
  [ 1 (hdr) ][ mask=110 (3b) ][ seq: 6b ][ ack: 1b ][ mode: 3b ][ 2b zero pad ]   (arg omitted, -5b)

Idle   (seq=0, ack=false, mode=0, arg=0):     Mode 0 = 19b vs Mode 1 =  5b -> Mode 1 (1 B: 01)
  [ 1 (hdr) ][ mask=000 (3b) ][ ack: 1b ][ 3b zero pad ]                           (3 fields omitted, -14b)
```

### Bounded LEB128 Varints & Containers

```text
Bounded LEB128 (uint32 / int32, 4 data chunks + 4-bit tail, 8..36 bits; signed uses ZigZag):
  1 chunk  (0..127 / -64..63):        [ 0 | 7b ]                                      =  8 bits
  2 chunks (128..16383):              [ 1 | 7b ][ 0 | 7b ]                            = 16 bits
  3 chunks (16384..2097151):          [ 1 | 7b ][ 1 | 7b ][ 0 | 7b ]                  = 24 bits
  4 chunks (2097152..268435455):      [ 1 | 7b ][ 1 | 7b ][ 1 | 7b ][ 0 | 7b ]        = 32 bits
  5 chunks (268435456..4294967295):   [ 1 | 7b ][ 1 | 7b ][ 1 | 7b ][ 1 | 7b ][ 4b ]  = 36 bits
  (uint16/int16: 8/16/18 bits; uint64/int64: 8..72 bits; overlong encodings -> InvalidVarint)

optional T (1-bit presence):          None: [ 0 ]    Some(x): [ 1 ][ T ]
sparse T (1-bit zero flag):           0:    [ 0 ]    x != 0:  [ 1 ][ T ]
(optional sparse T) array element:    None: [ 0 ]    Some(0): [ 1 ][ 0 ]    Some(x): [ 1 ][ 1 ][ T ]

Bounded array sbits7 rssi_hist[..16] (17 possible lengths 0..16):
  Mode 0 / struct / optional:         [ len   (5b: 0..16) ][ e0 (7b) ] ... [ eN-1 ]
  Mode 1 (mask = 1, Max >= 2):        [ len-1 (4b: 0..15) ][ e0 (7b) ] ... [ eN-1 ]  (saves 1 bit)

Constant wire directives (protocol interop / sync words):
  struct Frame { byte 0xAA, 0b0101_0101; bit 1; reserved 7; TelemetryFrame body; }
  -> [ 0xAA ][ 0x55 ][ 0x01 ][ TelemetryFrame ... ]
```

Every compiled unit and every individual type also gets a deterministic 32-bit FNV-1a **`SchemaHash`** over its canonical AST (independent of whitespace, comments, `const` aliases, and `clamped`) for out-of-band handshake checks.

---

## Interactive Playground

Try BISTRO directly in your browser at **[p-i-n.github.io/bistro](https://p-i-n.github.io/bistro/)**, or open [`tools/playground.html`](tools/playground.html) locally — it is a single self-contained HTML file that works completely offline with zero build step. Edit `.bistro` schemas live, encode instances, decode raw hex captures, compare `Auto` vs. `Force Mode 0` / `Force Mode 1`, and inspect every bit and zero-suppression mask interactively.

---

## VS Code Extension

Full IDE support for `.bistro` schemas lives in [`editors/vscode/`](editors/vscode/README.md), powered by the zero-dependency TypeScript `@bistro/core` compiler/codec engine (`editors/bistro-core/`):

* **Language support:** TextMate syntax highlighting (including `bit`/`byte` directives, `0b...` binary literals, and parenthesized element modifiers), bracket/comment rules, folding, and snippets (`bistro`, `message`, `struct`, `union`, `enum`, `flags`, `qnorm`, `fixed`, `intrange`, `optarray`, `bit`, `byte`, `const`).
* **Multi-file Language Server (LSP):** live diagnostics across `import`s with unsaved-buffer propagation, `<= 254` B packet-cap enforcement, naming convention warnings, Go to Definition, Find All References, Rename Symbol, clickable `import` links, Document Outline, Semantic Tokens, and context-aware Autocomplete.
* **Protocol engineering tools:**
  * **CodeLens** above `syntax` (unit `SchemaHash`) and every declaration (`min..max bits (bytes) · M bits mask · 0xHASH`), with one-click `Show/Hide field hints` for per-field bit widths and `Inspect`.
  * **Cursor Status Bar & Rich Hover Cards** showing live wire bit widths, quantization math (`qnorm`, `fixed`, `int<min, max>`), LEB128 bounds, and zero-suppression mask indices.
  * **Embedded Bitstream Inspector** (`BISTRO: Open Bitstream Inspector`) synced live with the active `.bistro` file (including multi-file `import`s), with `Auto` / `Force Mode 0` / `Force Mode 1` comparison, paged `Bit-Stream` / `Wire Bytes` / `Breakdown` views, and strict hex decoding.
  * **Compiler integration:** `BISTRO: Compile Schema` command and `type: "bistro"` VS Code Task Provider wired to `tools/bistroc.py`.

To build and test the extension locally:

```sh
npm --prefix editors/bistro-core test
npm --prefix editors/vscode install
npm --prefix editors/vscode run typecheck
npm --prefix editors/vscode run build
npm --prefix editors/vscode test
```

Open `editors/vscode` in VS Code and press **F5** to launch an Extension Development Host, or package a `.vsix` with `npx @vscode/vsce package`. See [`editors/vscode/README.md`](editors/vscode/README.md) for details.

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

	std::array<uint8_t, bistro::traits<TelemetryFrame>::max_bytes> wire{};

	const TelemetryFrame tx{
		.frame_id = 42,
		.accel = std::nullopt,
		.battery = 1.0f,
		.temp_c = 22.5f,
		.status = StatusFlags::GPS_LOCK,
		.uptime_s = 3600,
		.rssi_hist = { { -58, -61, -55 } },
		.mem_allocs = { { 0, 128, 0, 0 } },
	};

	const auto written = bistro::encode( tx, wire ); // std::expected<size_t, bistro::error>
	if ( !written )
		return false;

	TelemetryFrame rx{};
	const auto read = bistro::decode( std::span<const uint8_t>( wire ).first( *written ), rx );
	return read && *read == *written && rx == tx;
}
```

Unions inherit from `bistro::union_of`, provide `make_<variant>` factories, and support compile-time exhaustive `bistro::match` (with optional `bistro::otherwise_t` fallback arms); see [TUTORIAL.md](TUTORIAL.md) for union examples.

**CMake integration:** `add_subdirectory(bistro)` (or `FetchContent` / `find_package(bistro CONFIG)`), `target_link_libraries(app PRIVATE bistro::bistro)`, and `bistro_generate_cpp(TARGET app SCHEMAS sensor_node.bistro)`. Or simply add `src/` to your include path with `-std=c++23`.

### C# (.NET 8+, `src/Bistro.NET/`)

Zero-allocation runtime (`namespace Bistro`) using `Span<byte>`, `ReadOnlySpan<byte>`, `Half`, overlapped explicit-layout unions, `NaN`-reflexive value-semantic `IEquatable<T>` + `GetHashCode`, and `[InlineArray]` buffers with zero managed heap allocations during encode/decode.

```csharp
using System;
using Sensor.Node;
using Bistro;

Span<byte> wire = stackalloc byte[TelemetryFrame.MaxBytes];

var tx = new TelemetryFrame
{
    FrameId = 42,
    Accel = null,
    Battery = 1.0f,
    TempC = 22.5f,
    Status = StatusFlags.GpsLock,
    UptimeS = 3600,
};
tx.RssiHist.TrySet([-58, -61, -55]);
tx.MemAllocs.TrySet([0, 128, 0, 0]);

if (tx.Encode(wire, out int written) != BistroError.Ok)
    return;

if (TelemetryFrame.Decode(wire[..written], out var rx, out int read) == BistroError.Ok)
{
    // rx == tx
}
```

Reference `src/Bistro.NET/Bistro.NET.csproj` (defaults to `net8.0`; override with `-p:BistroTargetFramework=net10.0` if needed).

### JavaScript (ES Modules, `--js-out`)

Zero-dependency ES modules (`bistro_runtime.js` + `<schema>.bistro.js`) for browsers, Node.js, Deno, and Bun using `Uint8Array`, `DataView`, `BigInt` for integers outside safe range and `>= 32`-bit `flags`, and strict `SPEC.md` validation.

```js
import { StatusFlags, TelemetryFrame } from "./gen/js/sensor_node.bistro.js";

const tx = new TelemetryFrame({
  frame_id: 42,
  accel: null,
  battery: 1.0,
  temp_c: 22.5,
  status: StatusFlags.GPS_LOCK,
  uptime_s: 3600,
  rssi_hist: [-58, -61, -55],
  mem_allocs: [0, 128, 0, 0],
});

const wire = tx.encode(); // Uint8Array
const { value: rx, bytesRead } = TelemetryFrame.decode(wire);
```

### Python 3.11+ (`--python-out`)

Self-contained `@dataclass` + `IntEnum`/`IntFlag` modules (`bistro_runtime.py` + `<schema>_bistro.py`) with zero external dependencies, ideal for tooling, HIL test benches, and protocol scripting.

```python
from sensor_node_bistro import StatusFlags, TelemetryFrame

tx = TelemetryFrame(
    frame_id=42,
    accel=None,
    battery=1.0,
    temp_c=22.5,
    status=StatusFlags.GPS_LOCK,
    uptime_s=3600,
    rssi_hist=[-58, -61, -55],
    mem_allocs=[0, 128, 0, 0],
)
wire = tx.encode()  # bytes
rx, bytes_read = TelemetryFrame.decode(wire)
```

### Markdown Documentation (`--markdown-out` / `--md-out`)

Generates clean `<schema>.bistro.md` protocol documentation directly from `.bistro` schemas — including wire bit/byte budgets, `SchemaHash` values, cross-file type links, and leading/trailing schema comments as descriptions.

See [tests/schemas/commands.bistro.md](tests/schemas/commands.bistro.md) (generated from [tests/schemas/commands.bistro](tests/schemas/commands.bistro)) for an example output.

---

## Repository Layout

```text
TUTORIAL.md         Step-by-step guide to BISTRO concepts and features
SPEC.md             Complete BISTRO v1 grammar, wire format & SchemaHash spec
src/
  bistro/           Header-only C++23 runtime (<bistro/bistro.hpp>)
  Bistro.NET/       Zero-allocation C# (.NET 8+) runtime (namespace Bistro)
tools/
  bistroc.py                   Zero-dependency BISTRO v1 compiler CLI
  bistroc_generator_cpp.py       C++23 aggregate + traits generator
  bistroc_generator_csharp.py    C# (.NET 8+) generator
  bistroc_generator_js.py        JavaScript (ES module) generator
  bistroc_generator_markdown.py  Markdown schema documentation generator
  bistroc_generator_python.py    Python 3.11+ reference generator
  playground.html                Self-contained interactive schema & bitstream inspector
editors/
  bistro-core/      Zero-dependency TypeScript BISTRO compiler & codec engine
  vscode/           VS Code extension (syntax, multi-file LSP, CodeLens, Bitstream Inspector)
tests/
  schemas/          Shared .bistro test schemas and example generated Markdown docs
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

### VS Code extension & `@bistro/core` tests

```sh
npm --prefix editors/bistro-core test
npm --prefix editors/vscode run typecheck
npm --prefix editors/vscode run build
npm --prefix editors/vscode test
```

## License

BSD 3-Clause. See [LICENSE](LICENSE).
