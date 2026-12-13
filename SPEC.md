# BISTRO v1 Specification

**BISTRO** (*Bit-Stream Objects*) — A compact, bit-packed serialization DSL for tiny payloads with matching schemas on both ends.

## 1. Grammar (`.bistro`)

```ebnf
file         = "syntax" "=" "\"bistro1\"" ";"
               "package" ident { "." ident } ";"
               { "import" string ";" }
               { decl } ;

decl         = const_decl | enum_decl | struct_decl | message_decl | union_decl ;
const_decl   = "const" ident "=" [ "-" ] uint ";" ;
enum_decl    = "enum" ident ":" enum_type "{" { ident "=" [ "-" ] uint ";" } "}" ;
enum_type    = ubits_type | sbits_type
             | "uint8" | "uint16" | "uint32" | "uint64"
             | "int8"  | "int16"  | "int32"  | "int64" ;
struct_decl  = "struct" ident "{" { field } "}" ;
message_decl = "message" ident "{" { field } "}" ;
union_decl   = "union" ident "{" { ( type ident | ident ) ";" } "}" ;

field        = [ "optional" ] type ident ";" ;
type         = base_type [ "[" ( bound | ".." bound ) "]" ] ;
bound        = uint | qual_ident ;
base_type    = "bool" | ubits_type | sbits_type
             | "uint8" | "uint16" | "uint32" | "uint64"
             | "int8"  | "int16"  | "int32"  | "int64"
             | "float16" | "float" | "double"
             | unorm_type | snorm_type
             | "bytes" | qual_ident ;

ubits_type   = "ubits1" .. "ubits64" ;
sbits_type   = "sbits2" .. "sbits64" ;
unorm_type   = "unorm2" .. "unorm24" ;
snorm_type   = "snorm2" .. "snorm24" ;
```

**Static Rules:**
* Declaration order is wire order (no field numbers). Comments: `//` and `/* ... */`.
* No cyclic types (`MaxBits` is always finite) and no cyclic imports. Imports are non-transitive (referenced types and `const` bounds must be declared in the current file or a direct `import`).
* `const`: compile-time 64-bit integer constant (`[-2^63, 2^64 - 1]`); usable as an array bound when in `1..254`.
* `uint8` / `int8` are exact aliases for fixed 8-bit `ubits8` / `sbits8`.
* `bytes[N]` and `bytes[..Max]` require a fixed or bounded length and are wire-identical to `ubits8[N]` and `ubits8[..Max]`.
* `enum`: explicit integer underlying type (`ubits1..ubits64`, `sbits2..sbits64`, `uint8`/`16`/`32`/`64`, `int8`/`16`/`32`/`64`); `>= 1` enumerators; unique values within the underlying type's range (negative values allowed for signed types); MUST define an enumerator with value `0`.
* `struct`: max **32 fields**. `message`: max **32 fields**. `union`: `1 <= K <= 255` variants (unit variants like `Ping;` take 0 payload bits).
* `optional T` is allowed on any type except nested `optional`. Array bounds `1 <= N, Max <= 254`; array element types MUST have `MaxBits >= 1`.
* **Packet size cap:** Every `struct`, `message`, and `union` MUST satisfy `MaxBytes <= 254` (`MaxBits <= 2032`), ensuring every encoded payload fits in a 1-byte `uint8_t` length prefix and a single 254-byte COBS block (`<= 256` framed wire bytes including code byte and `0x00` delimiter).

---

## 2. Bitstream & Framing

* **Bit order:** LSB-first within bytes (bit 0 = `0x01`, bit 7 = `0x80`); multi-bit values packed LSB-first. No byte alignment between fields or nested types.
* **End padding:** Encoder pads the final partial byte with `0` bits. Decoder **MUST reject** non-zero padding (`InvalidPadding`).
* **Trailing bytes:** Decoder consumes `ceil(bits_read / 8)` bytes and returns `bytes_read` (extra trailing bytes are allowed for framing/streaming).

---

## 3. Type Wire Encodings

| Type | Bits | Encoding |
| :--- | :--- | :--- |
| `bool` | 1 | `0` = false, `1` = true |
| `ubitsW` / `uint8` | `W` / 8 | Unsigned `[0, 2^W - 1]`, LSB-first; out of range on encode → `OutOfRange` |
| `sbitsW` / `int8` | `W` / 8 | Two's complement `[-2^(W-1), 2^(W-1) - 1]`, LSB-first, sign-extended on decode; out of range on encode → `OutOfRange` |
| `uint16` / `uint32` / `uint64` | 9..17 / 9..35 / 9..71 | **Prefix varint** (§3.1) |
| `int16` / `int32` / `int64` | 9..17 / 9..35 / 9..71 | **ZigZag** `((v << 1) ^ (v >> (W - 1)))` → **Prefix varint** (§3.1) |
| `float16` / `float` / `double` | 16 / 32 / 64 | IEEE 754 binary16/32/64 raw bits, LSB-first |
| `unormW` | `W` | `[0.0, 1.0]` quantized as `ubitsW` (§3.2) |
| `snormW` | `W` | `[-1.0, 1.0]` quantized as `sbitsW` (§3.2) |
| `enum : T` | Same as `T` | Encoded as its underlying integer type `T` (`ubitsW`/`sbitsW` fixed, `uint8`/`int8` fixed 8-bit, `uint16..64`/`int16..64` prefix varint); undefined value on encode → `OutOfRange`, on decode → `InvalidEnum` |
| `T[N]` / `bytes[N]` | `N * bits(T)` | `N` elements inline, 0 length bits |
| `T[..Max]` / `bytes[..Max]` *(normal)* | `ceil(log2(Max + 1)) + len * bits(T)` | `len` (`0..Max`), then `len` elements; `len > Max` → `InvalidLength` |
| `optional T` | `1` or `1 + bits(T)` | `0` (absent), or `1` + encoded `T` |
| `struct` | `sum(bits(field_i))` | **0 header bits**; fields inline in declaration order |
| `union` (`K` variants) | `ceil(log2(K)) + bits(V_i)` | Tag `0..K-1` (0 bits if `K == 1`) + active payload; tag `>= K` → `InvalidTag` |
| `message` | See §4 | **1-bit header** + zero-suppression mask |

### 3.1 Prefix Varint (`uint16`, `uint32`, `uint64`)
For a `B`-byte varint (`B` in `{2, 4, 8}`), choose the smallest byte count `n = k + 1` in `[1, B]` that holds `u`:
1. Write **`k` one-bits** (`1`), followed by a **`0` bit if `k < B - 1`** (written in order into the LSB-first stream; total prefix = `min(k + 1, B - 1)` bits).
2. Write the lowest **`8 * n` bits** of `u` (LSB-first).

| Type | Byte count `n` | Prefix (stream order) | Total bits | Range (`uint` / `int` ZigZag) |
| :--- | :--- | :--- | :--- | :--- |
| `uint16` / `int16` | 1 / 2 | `0` / `1` | **9** / **17** | `0..255` (`-128..127`) / full 16-bit |
| `uint32` / `int32` | 1 / 2 / 3 / 4 | `0` / `10` / `110` / `111` | **9** / **18** / **27** / **35** | 1B / 2B / 3B / 4B |
| `uint64` / `int64` | 1..7 / 8 | `0`..`1111110` / `1111111` | **9**..**63** / **71** | 1B..7B / 8B |

**Canonical check:** On decode, if `k > 0` and `u < (1 << (8 * k))`, return `InvalidVarint`.

### 3.2 Normalized Floats (`unorm2..24`, `snorm2..24`)
Rounding uses **round half away from zero** for exact cross-language determinism:
* **`unormW`** (`M = 2^W - 1`, exact in `float`):
  * Encode: reject `NaN`, `< 0.0`, or `> 1.0` (`OutOfRange`); else `q = floor(x * M + 0.5)` as `ubitsW`.
  * Decode: `x = q / M`.
* **`snormW`** (`M = 2^(W-1) - 1`, exact in `float`; exact `-1.0`, `0.0`, `+1.0`):
  * Encode: reject `NaN`, `< -1.0`, or `> 1.0` (`OutOfRange`); else `q = sign(x) * floor(|x| * M + 0.5)` as `sbitsW` in `[-M, +M]`.
  * Decode: reject `q == -2^(W-1)` (`OutOfRange`); else `x = q / M`.

---

## 4. `message` Zero-Suppression

A field (`M <= 32` total) is **maskable** iff it can be zero **and** its zero representation in Mode `0` takes `>= 2` bits. All other fields are **non-maskable** — specifically:
1. Any field whose Mode `0` zero encoding is `0` or `1` bit (`bool`, `ubits1`, `enum : ubits1`, `optional T`, `T[..1]`, `bytes[..1]`, 0/1-bit `struct` / `message` / `T[N]`), or
2. Any field that cannot be zero (a non-optional `union`, or an `enum` / `struct` / `message` / `T[N]` that cannot be zero).

*(If `M == 0`, omit the 1-bit header; wire-identical to `struct`.)*

**Zero definition:**
* Integers / enums: `== 0`.
* `float16` / `float` / `double`: `== +0.0` or `-0.0` *(suppressed `-0.0` decodes as `+0.0`)*.
* `unormW` / `snormW`: in-range value whose quantized wire integer `q == 0` *(suppressed near-zero values decode as `+0.0`; out-of-range / `NaN` values are **not** zero so `encode` rejects them with `OutOfRange`)*.
* `T[..Max]` / `bytes[..Max]`: `len == 0`.
* `T[N]` / `bytes[N]` / `struct` / `message`: all elements/fields are zero (recursively).
* `optional T`: absent (`nullopt` / `null`). *(`Some(0)` and `Some([])` are **not** zero.)*

**Wire Modes (when `M > 0`):**
* **Mode `0` (Full):** `0` bit + all fields encoded normally (§3).
* **Mode `1` (Masked):**
  * When `M == 1`: `1` bit + **0 mask bits** (`mask` is implicitly `0`: the single maskable field is zero/omitted; only non-maskable fields are written inline).
  * When `M >= 2`: `1` bit + `M`-bit mask (bit `i` = `1` iff maskable field `i` is non-zero), then fields in order:
    * **Non-maskable field:** written inline (§3).
    * **Mask bit `0`:** omitted; decoded as zero.
    * **Mask bit `1`:**
      * **Bounded `T[..Max]` / `bytes[..Max]` (`Max >= 2`):** write `len - 1` in `ceil(log2(Max))` bits, then `len` elements; `len > Max` → `InvalidLength`.
      * **All other maskable types:** written normally (§3).

**Selection & Bound:** Encoder emits Mode `1` iff `bits_masked < bits_full` (equivalently `mask == 0` when `M == 1`, or `saved_bits > M` when `M >= 2`), else Mode `0`. `MaxBits` = worst-case Mode `0`; `MaxBytes = ceil(MaxBits / 8)`.

---

## 5. Canonical Schema Fingerprint (`SchemaHash`)

1. Collect the target type set and sort lexicographically by fully qualified name (`pkg.Type`):
   * **Unit `SchemaHash`** (`kSchemaHash` / `BistroSchema.SchemaHash` / module `SCHEMA_HASH`): all types declared in the compiled root unit + imports.
   * **Per-Type `SchemaHash`** (`bistro::traits<T>::schema_hash` / `T.SchemaHash` / `T.SCHEMA_HASH`): `T` plus all types transitively reachable from `T`.
2. Emit canonical UTF-8 descriptors (independent of whitespace, comments, `const` aliases, imports, or top-level order; preserving member names, order, kinds, widths, resolved bounds, and sorted enum values):
   * `E:<fqn>:<uW|sW|vu16|vu32|vu64|vs16|vs32|vs64>:<name>=<val>,...;`
   * `S:<fqn>:<name>:<type_sig>,...;`
   * `M:<fqn>:<name>:<type_sig>,...;`
   * `U:<fqn>:<name>:<type_sig|unit>,...;`
3. Hash with **FNV-1a 32-bit** (offset `0x811C9DC5`, prime `0x01000193`).

---

## 6. Errors & Language Bindings

**Errors:** `Ok`, `BufferTooSmall`, `OutOfRange`, `UnexpectedEof`, `InvalidPadding`, `InvalidEnum`, `InvalidTag`, `InvalidLength`, `InvalidVarint`.

| BISTRO | C++23 (`<bistro/bistro.hpp>`) | C# (.NET 8+, `Bistro`) | Python 3.11+ | JavaScript (ESM) |
| :--- | :--- | :--- | :--- | :--- |
| `bool` | `bool` | `bool` | `bool` | `boolean` |
| `ubits1..64` / `uint8..64` | `uint8_t` / `uint16_t` / `uint32_t` / `uint64_t` | `byte` / `ushort` / `uint` / `ulong` | `int` | `number` (`<=53b`) / `bigint` (`>53b`) |
| `sbits2..64` / `int8..64` | `int8_t` / `int16_t` / `int32_t` / `int64_t` | `sbyte` / `short` / `int` / `long` | `int` | `number` (`<=53b`) / `bigint` (`>53b`) |
| `float16` / `float` / `double` | `bistro::float16` / `float` / `double` | `Half` / `float` / `double` | `float` | `number` |
| `unorm2..24` / `snorm2..24` | `float` | `float` | `float` | `number` |
| `T[N]` / `T[..Max]` | `std::array<T, N>` / `bistro::repeated<T, Max>` | `[InlineArray(N)]` / `BistroRepeated<T, Buf>` | `list[T]` | `Array<T>` |
| `bytes[N]` / `bytes[..Max]` | `std::array<uint8_t, N>` / `bistro::bytes<Max>` | `[InlineArray(N)]` / `BistroBytes<Buf>` | `bytes` | `Uint8Array` |
| `optional T` / `union` | `bistro::optional<T>` / `struct : bistro::union_of<Tag, T...>` | `T?` / overlapped tagged `struct` | `T \| None` / `@dataclass` | `T \| null` / tagged `class` |
| Codec style | Plain aggregates + compact `constexpr` ROM tables + per-type feature-pruned interpreter, `std::expected`, `std::span`, no heap/RTTI/exceptions | `struct : IBistroCodec<T>, IEquatable<T>`, `Span<byte>`, zero-alloc | `encode()` / `decode()` | `encode()` / `encodeInto()` / `decode()` |

---

## 7. Example

```bistro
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
