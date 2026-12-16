# BISTRO Tutorial

This tutorial builds an intuition for **BISTRO** (*Bit-Stream Objects*) from the ground up and walks through every feature of the language and wire format. By the end, you will know how to design bit-tight, zero-allocation protocols for embedded links (CAN, BLE, LoRa, sub-GHz, UART) and compile them to C++23, C#, JavaScript, and Python.

For the formal grammar and edge-case rules, keep [SPEC.md](SPEC.md) handy as a reference.

---

## Contents

1. [The Mental Model: Bits, Not Bytes](#1-the-mental-model-bits-not-bytes)
2. [Anatomy of a `.bistro` File](#2-anatomy-of-a-bistro-file)
3. [Choosing the Right Scalar Type](#3-choosing-the-right-scalar-type)
4. [Domain Types: `enum` and `flags`](#4-domain-types-enum-and-flags)
5. [Arrays, `bytes`, `string`, and `ascii`](#5-arrays-bytes-string-and-ascii)
6. [`struct`, `message`, and Adaptive Zero-Suppression](#6-struct-message-and-adaptive-zero-suppression)
7. [Sum Types with `union`](#7-sum-types-with-union)
8. [Field & Element Modifiers (`optional`, `sparse`, `clamped`, `truncated`)](#8-field--element-modifiers-optional-sparse-clamped-truncated)
9. [Wire Directives (`reserved`, `align`, `bit`, `byte`)](#9-wire-directives-reserved-align-bit-byte)
10. [Versioning with `SchemaHash`](#10-versioning-with-schemahash)
11. [Strict Validation & Error Handling](#11-strict-validation--error-handling)
12. [Compiling & Using Generated Code](#12-compiling--using-generated-code)
13. [Putting It All Together: A Multi-File Rover Link Protocol](#13-putting-it-all-together-a-multi-file-rover-link-protocol)

---

## 1. The Mental Model: Bits, Not Bytes

Most serialization formats assume you have bytes to spare: they tag every field, pad fields to byte boundaries, and allocate memory dynamically. On constrained links — an 8-byte CAN 2.0 frame, a 20-byte BLE ATT notification, or a LoRa payload where every byte costs battery and airtime — that overhead dominates the payload.

BISTRO starts from three deliberate design choices:

1. **Both ends share the schema.** There are no field numbers or wire-type tags on the wire. Declaration order *is* wire order, and schema agreement is checked out-of-band via a 32-bit `SchemaHash`.
2. **Everything is packed into a continuous LSB-first bitstream.** A 3-bit enum followed by a 1-bit flag and a 5-bit sensor reading takes 9 bits (2 bytes), not 3+ bytes.
3. **Every type has a hard compile-time upper bound (`MaxBits <= 2032` / `MaxBytes <= 254`).** That guarantees every message fits in a 1-byte length prefix or a single 254-byte COBS block (`<= 256` B framed), and allows exact stack-allocated buffers with zero heap allocation.

### Seeing LSB-First Bit Packing

Consider a tiny `struct` with 9 bits of data:

```bistro
syntax = "bistro1";
package demo;

struct SensorSample {
  ubits3 channel; // 0..7   (3 bits)
  bool valid;     // 0..1   (1 bit)
  ubits5 reading; // 0..31  (5 bits)
}
```

Suppose we encode `SensorSample { channel = 5 (0b101), valid = true (1), reading = 21 (0b10101) }`.

BISTRO writes bits **LSB-first** into each byte (bit 0 is `0x01`, bit 7 is `0x80`):

```text
Bit index:   0  1  2 | 3 | 4  5  6  7 || 8 | 9 10 11 12 13 14 15
Field:      [channel]| v |[ reading  ]||[r]|[  zero padding    ]
Bit value:   1  0  1 | 1 | 1  0  1  0 || 1 | 0  0  0  0  0  0  0
             \________ Byte 0 ________/  \_______ Byte 1 _______/
             MSB..LSB = 0101_1101 = 0x5D  MSB..LSB = 0000_0001 = 0x01
```

Wire output: **`5D 01`** (2 bytes).

Two important framing guarantees apply to every BISTRO type:

* **Strict end padding:** The encoder pads the trailing unused bits of the final byte with `0`s (`bits 9..15` above). The decoder **verifies** those bits are `0` and rejects corrupted or misaligned packets with `InvalidPadding`.
* **Trailing bytes allowed:** The decoder consumes exactly `ceil(bits_read / 8)` bytes and returns `bytes_read`. Any bytes after the packet (such as an appended CRC or the next message in a ring buffer) are left untouched.

---

## 2. Anatomy of a `.bistro` File

Every schema file starts with a syntax version and package name, followed by optional `import`s and declarations:

```bistro
// common.bistro
syntax = "bistro1";
package rover.common;

/* Compile-time 64-bit integer constants support decimal, hex (0x),
   binary (0b), negative values, and '_' digit separators. */
const MAX_SAMPLES = 8;
const SYNC_WORD   = 0xA5;
const HEADER_MASK = 0b1010_0101;

struct Vec3 {
  qnorm10<-1.0, 1.0> x;
  qnorm10<-1.0, 1.0> y;
  qnorm10<-1.0, 1.0> z;
}
```

Another schema can import it and reference types or constants using their qualified package name (`rover.common.Vec3`, `rover.common.MAX_SAMPLES`):

```bistro
// telemetry.bistro
syntax = "bistro1";
package rover.link;

import "common.bistro";

struct ImuPacket {
  rover.common.Vec3 accel;
  ubits4 samples[..rover.common.MAX_SAMPLES];
}
```

Key rules to keep in mind:

* **Non-transitive imports:** If `a.bistro` imports `b.bistro`, and `b.bistro` imports `c.bistro`, `a.bistro` must explicitly `import "c.bistro";` to reference types from `c`. Cyclic imports and cyclic types are rejected at compile time (so `MaxBits` is always finite).
* **Search paths:** Pass `-I ./schemas` to `tools/bistroc.py` (or configure `bistro.includePaths` in VS Code) for shared schema directories.
* **Naming conventions:** `bistroc.py` checks conventional names (`CamelCase` for types, `lower_snake_case` for fields, `UPPER_SNAKE_CASE` for `const`/enum/flag entries) and emits warnings (promote to errors with `--Werror`).

---

## 3. Choosing the Right Scalar Type

One of BISTRO's biggest wins is letting you describe the *exact domain* of each number instead of rounding up to 8, 16, or 32 bits.

### 3.1 Booleans & Fixed Bit-Width Integers

| Type | Wire Width | Range | Notes |
| :--- | :--- | :--- | :--- |
| `bool` | 1 bit | `false` / `true` | `0` = false, `1` = true |
| `ubits1` .. `ubits64` | `W` bits | `[0, 2^W - 1]` | `uint8` is an exact alias for `ubits8` |
| `sbits2` .. `sbits64` | `W` bits | `[-2^(W-1), 2^(W-1) - 1]` | Two's complement; `int8` aliases `sbits8` |

On encode, BISTRO verifies the value fits in `W` bits — passing `64` to a `ubits6` field fails with `OutOfRange` rather than silently truncating (unless you opt in with `clamped`).

### 3.2 Bounded / Offset Integers: `int<min, max>`

Suppose a radio channel is always between `100` and `115`, or a temperature offset is always between `-40` and `85`.

* With `ubits7`, `100..115` wastes 7 bits (values `0..99` and `116..127` are impossible).
* With `int<100, 115>`, there are only `115 - 100 + 1 = 16` valid values, so BISTRO stores `v - 100` in **4 bits** (`ceil(log2(16))`).

General rule:

* Width: `W = ceil(log2(max - min + 1))` (`1 <= W <= 64`).
* Wire value: unsigned offset `v - min`.
* Strict decode: if the received `W`-bit integer is `> max - min` (for example, `11..15` in `int<10, 20>`), the decoder rejects it with `OutOfRange`.
* Bounds can be negative (`int<-100, -10>`) or named `const` identifiers (`int<MIN_CH, MAX_CH>`).

### 3.3 Variable-Length Integers (Bounded LEB128)

For counters, timestamps, or deltas that are *usually* small (`0..127`) but *occasionally* large, fixed widths waste bits. BISTRO's `uint16`, `uint32`, `uint64` and signed `int16`, `int32`, `int64` use **Bounded LEB128**:

* Each chunk carries 7 data bits + 1 continuation bit (MSB = `1` if more chunks follow, `0` if last).
* **Key improvement over standard LEB128:** because the maximum bit width `W` is known, the **final chunk drops the continuation bit** and writes only the remaining bits!

| Type | Chunk sizes (bits) | Total wire bits | Signed encoding |
| :--- | :--- | :--- | :--- |
| `uint16` / `int16` | `8`, `8`, `2` | **8**, **16**, or **18** | ZigZag (`0, -1, 1, -2, 2, ...` → `0, 1, 2, 3, 4, ...`) |
| `uint32` / `int32` | `8`, `8`, `8`, `8`, `4` | **8**, **16**, **24**, **32**, or **36** | ZigZag |
| `uint64` / `int64` | `8` × 8 + `8` | **8** .. **72** (steps of 8) | ZigZag |

Why ZigZag for signed varints? In two's complement, `-1` has all bits set (`0xFFFF_FFFF`), which would take 36 bits in unsigned LEB128. ZigZag maps small negative numbers to small unsigned integers (`-1 → 1`, `-2 → 3`, `-64 → 127`), so `int32` values in `[-64, 63]` encode in just **8 bits**.

On decode, **overlong (non-canonical) varints** — where a multi-chunk varint ends with a zero final chunk, like `0x80 0x00` for `0` — are strictly rejected with `InvalidVarint`.

> **Tip:** `uint8` and `int8` are *not* varints — they are always fixed 8-bit aliases for `ubits8` and `sbits8` because an 8-bit varint would never save space.

### 3.4 Floating-Point & Quantized Numbers

Sending a raw 32-bit IEEE `float` for a battery level or a `0.25 °C` temperature reading burns 4 bytes when 4–10 bits carry all the precision your sensor actually has. BISTRO provides three floating-point families:

#### 1. IEEE 754 Floats: `float16`, `float`, `double`
Raw binary16 (16 bits), binary32 (32 bits), and binary64 (64 bits) packed LSB-first. Use these when you genuinely need wide dynamic range (exponent + mantissa).

#### 2. Quantized Normalized Floats: `qnormW<min, max>` (`W` in `2..24`)
Maps a continuous range `[min, max]` linearly into `W` bits, exposed as a normal `float` (or JS `number`) in generated code:

* **Asymmetric (`min != -max`), e.g. `qnorm4<0.0, 1.0> battery;`:**
  Uses unsigned `ubitsW` with `M = 2^W - 1` steps (`0` → `min`, `M` → `max`). With 4 bits (`M = 15`), `0.0`, `0.2`, `0.4`, `0.6`, `0.8`, and `1.0` are all represented cleanly in half a byte.
* **Symmetric (`min == -max`), e.g. `qnorm10<-1.0, 1.0> x;`:**
  Uses signed `sbitsW` over `[-(2^(W-1) - 1), +(2^(W-1) - 1)]` so that **`0.0` is always represented exactly** (critical for IMU axes, steering angles, and zero-suppression!). For 10 bits, `q` ranges from `-511` to `+511`; the unused two's-complement extreme `-512` (`-2^(W-1)`) is forbidden and rejected on decode (`OutOfRange`).
* `NaN` is always rejected with `OutOfRange`, even when `clamped`.

#### 3. Linearly Scaled Fixed-Point: `fixed<min, max, step>`
When your sensor or specification has an **exact physical step size**, use `fixed<min, max, step>`:

```bistro
fixed<-40.0, 85.0, 0.25> temp_c; // (85 - (-40)) / 0.25 = 500 steps -> 9 bits (0..500)
fixed<0.0, 100.0, 0.5> throttle; // 200 steps -> 8 bits (0..200)
```

* The compiler checks using exact decimal arithmetic that `steps = (max - min) / step` is an exact integer in `1 .. 2^24 - 1`, and picks `W = ceil(log2(steps + 1))` bits.
* Both `qnormW` and `fixed` always bind to 32-bit `float` (or JS `number`) on the host — matching the 24-bit wire cap to IEEE 754 binary32's 24-bit significand (`double` is used only for intermediate quantization math).
* `min`, `max`, and exact `0.0` (when `0` falls on a step grid point) round-trip cleanly.
* Any received `q > steps` (e.g. `501..511` in `temp_c`) is rejected on decode with `OutOfRange`.

#### Quick Decision Guide

| Need | Use | Example |
| :--- | :--- | :--- |
| Exact physical resolution (sensor LSB) | `fixed<min, max, step>` | `fixed<-40.0, 85.0, 0.25> temp_c;` (9b) |
| Fixed bit budget over a normalized range | `qnormW<min, max>` | `qnorm10<-1.0, 1.0> accel_x;` (10b) |
| Wide dynamic range, compact | `float16` | `float16 vbat_v;` (16b) |
| Full precision IEEE float | `float` / `double` | `double lat_deg;` (64b) |

---

## 4. Domain Types: `enum` and `flags`

### `enum`

An `enum` specifies its exact underlying integer type — any fixed `ubitsW`/`sbitsW` or varint `uint16..64`/`int16..64`:

```bistro
enum DriveMode : ubits3 {
  IDLE = 0;        // Every enum MUST define a 0 enumerator
  MANUAL = 1;
  AUTONOMOUS = 2;
  RETURN_HOME = 3;
  ESTOP = 4;
}
```

Why must `0` be defined? Because default-initialized structs and zero-suppressed `message` fields decode omitted enums as `0`.

On encode, undefined values fail with `OutOfRange`; on decode, wire values `5`, `6`, `7` fail with `InvalidEnum`. Signed enums (`enum Err : sbits4 { OK = 0; TIMEOUT = -1; }`) are also supported.

### `flags`

A `flags` declaration defines a typed bitmask backed by `ubits1..64` (or `uint8`). The numbers are **bit indices** (`0 .. W - 1`), not powers of two:

```bistro
flags StatusFlags : uint8 {
  CHARGING = 0; // 1 << 0 = 0x01
  LOW_BATT = 1; // 1 << 1 = 0x02
  GPS_LOCK = 2; // 1 << 2 = 0x04
  FAULT    = 3; // 1 << 3 = 0x08
}
```

BISTRO computes `valid_mask = 0x0F`. If bit 4..7 is set on either encode or decode (`(raw & ~valid_mask) != 0`), it fails with `OutOfRange`. Generated bindings map `flags` cleanly to C++ `enum class` with bitwise operators (`|`, `&`, `^`, `~`), C# `[Flags] enum`, Python `IntFlag`, and JS frozen bitmask constants (`BigInt` when `W >= 32`).

---

## 5. Arrays, `bytes`, `string`, and `ascii`

All lengths in BISTRO are statically bounded in `1 .. 254` (using a literal or `const`), using C-style suffixes:

* **Fixed-length `[N]`:** Always writes exactly `N` elements with **0 length bits**.
* **Bounded-length `[..Max]`:** Writes a length prefix `0..Max` in `ceil(log2(Max + 1))` bits, followed by `len` elements. Lengths `> Max` fail with `OutOfRange` on encode (unless `truncated`) and `InvalidLength` on decode.

```bistro
const MAX_HIST = 16;

struct NetworkInfo {
  bytes mac[6];                  // Always 48 bits (0 length bits)
  bytes payload[..32];           // 6-bit length (0..32) + 8*len bits
  string name[..16];             // Valid UTF-8, capacity = 16 bytes
  ascii callsign[6];             // Always 6 printable ASCII chars = 42 bits (7b/char)
  ascii tag[..12];               // 4-bit length (0..12) + 7*len bits
  sbits7 rssi_hist[..MAX_HIST];  // 5-bit length (0..16) + 7*len bits
}
```

### `string` vs. `ascii`

* **`string[N]` / `string[..Max]`:** 8 bits per byte, capacity in UTF-8 bytes. Invalid UTF-8 is rejected with `OutOfRange` on encode and decode. With `truncated`, over-long strings are safely cut on a **UTF-8 codepoint boundary** (`<= Max` bytes) so multi-byte characters are never corrupted.
* **`ascii[N]` / `ascii[..Max]`:** Packs printable ASCII (`0x20..0x7E`) at **7 bits per character** — saving 12.5% over UTF-8. Capacities `N` and `Max` are still UTF-8 byte capacities. Non-printable or non-ASCII characters fail with `OutOfRange` unless you add `clamped`, which replaces them with `'?'` (`0x3F`).
* Note: Fixed `string[N]` is considered zero when all `N` bytes are `0x00`; fixed `ascii[N]` can never be zero because `0x00` is non-printable.

---

## 6. `struct`, `message`, and Adaptive Zero-Suppression

Both `struct` and `message` hold up to **32 named fields** (and up to **64 total members** including wire directives). The difference is how they handle zero values.

### `struct`: Zero Overhead, Fixed Framing

A `struct` writes **0 header bits** — every member is serialized unconditionally in declaration order. Use `struct` for:

* Small value types whose fields are usually non-zero (e.g., `ImuVec { x, y, z }`).
* Fixed-layout wire envelopes with leading `byte` / `bit` sync words.

### `message`: Adaptive Zero-Suppression

In telemetry and command packets, many fields are frequently `0` or empty: an error code is usually `0`, a command parameter is often unused, or a history array is empty on idle ticks.

A naive presence bitmap before every packet has a catch: when all fields *are* non-zero, the bitmap wastes `M` extra bits. BISTRO solves this with **adaptive per-packet mode selection**:

1. **Identify maskable fields:** A named field is **maskable** if it *can* be zero AND its Mode `0` zero representation takes **`>= 2` bits**.
   * Fields whose zero form is only 0 or 1 bit — `bool`, `ubits1`, `enum : ubits1`, `optional T`, scalar `sparse T`, `T[..1]`, and wire directives (`reserved`, `align`, `bit`, `byte`) — are **non-maskable** and always stay inline (putting a 1-bit field in a 1-bit mask could never save a single bit!).
   * Bounded arrays `T[..Max]` with `Max >= 2` (even `sparse T[..Max]` or `(optional T)[..Max]`) have `>= 2` length bits when empty, so they *are* maskable!
2. **Header bit (when `M >= 1`):** Every `message` starts with a 1-bit mode flag:
   * **Mode `0` (Full):** `[0]` followed by all members normally.
   * **Mode `1` (Masked):** `[1]` followed by an `M`-bit mask (bit `i` = `1` iff maskable field `i` is non-zero), then non-maskable members inline and only the maskable fields whose bit is `1`.
3. **Automatic selection:** On every `encode()`, the encoder computes the exact bit length of both modes (including exact stream bit positions if `align` is present) and chooses **Mode `1` iff it is strictly shorter than Mode `0`**.

#### Two Clever Bit-Saving Optimizations in Mode `1`

* **`M == 1` omits the mask bit:** If a `message` has only 1 maskable field, the *only* way Mode `1` can be shorter than Mode `0` is when that single field is zero. So Mode `1` emits `[1]` + **0 mask bits** and omits the field!
* **Masked bounded arrays (`Max >= 2`) encode `len - 1`:** When a bounded array's mask bit is `1`, we already know `len >= 1` (since `len == 0` would have mask bit `0`). So Mode `1` stores `len - 1` in `ceil(log2(Max))` bits instead of `len` in `ceil(log2(Max + 1))` bits — saving an extra bit whenever `Max` is a power of 2 (e.g. `[..16]` drops from 5 length bits to 4!).
* **`M == 0` omits the mode header:** If a `message` has zero maskable fields, it has 0 header bits and is wire-identical to a `struct`.

#### Walkthrough

```bistro
message NodeCommand {
  ubits6 seq;   // maskable (6b) -> mask[0]
  bool ack;     // inline   (1b) -> NOT maskable
  ubits3 mode;  // maskable (3b) -> mask[1]
  uint8 arg;    // maskable (8b) -> mask[2]
}
```

* **All fields active** (`seq=5, ack=true, mode=2, arg=0xA5`):
  * Mode `0`: `1 (hdr) + 6 + 1 + 3 + 8 = 19 bits` (3 B: `8A 2A 05`)
  * Mode `1`: `1 (hdr) + 3 (mask) + 6 + 1 + 3 + 8 = 22 bits`
  * Encoder picks **Mode `0`** (only 1-bit overhead vs. a `struct`).
* **`arg == 0`** (`seq=5, ack=false, mode=2, arg=0`):
  * Mode `0`: `19 bits`
  * Mode `1`: `1 (hdr) + 3 (mask=110) + 6 + 1 + 3 = 14 bits` (2 B: `57 10`)
  * Encoder picks **Mode `1`** (saves 5 bits / 1 byte).
* **Idle** (`seq=0, ack=false, mode=0, arg=0`):
  * Mode `1`: `1 (hdr) + 3 (mask=000) + 1 (ack) = 5 bits` (1 B: `01`) — saves 14 bits / 2 bytes!

#### What Counts as "Zero"?

* Integers, varints, `enum`, `flags`: `== 0` (after clamping if `clamped`).
* `int<min, max>`: only zeroable if `min <= 0 <= max` and value `== 0`.
* `float16` / `float` / `double`: `+0.0` or `-0.0` (suppressed `-0.0` decodes as `+0.0`).
* `qnorm` / `fixed`: only zeroable if `0.0` is an exact grid point (`has_exact_zero == true`) and the quantized integer equals `q_zero` (after clamping). For example, `0.01f` in `qnorm4<0.0, 1.0>` quantizes to `q_zero = 0`, gets suppressed, and decodes as `+0.0f`; meanwhile, a type whose grid does not contain an exact `0.0` (such as `fixed<-1.5, 1.5, 1.0>` or `qnorm2<-1.0, 3.0>`) is non-zeroable (non-maskable in `message`, and rejected by `sparse`).
* Bounded containers `[..Max]`: `len == 0`.
* Fixed arrays / `struct` / `message`: all elements/fields are recursively zero (and no non-zero `bit`/`byte` wire constants exist inside).
* `optional T`: absent (`nullopt` / `null`). Note that `Some(0)` and `Some([])` are **not** zero!

> **Permissive decode:** Decoders accept any well-formed Mode `0`, Mode `1`, or `sparse` stream even if a sender emitted a suboptimal mode — keeping MCU decoder Flash tiny.

---

## 7. Sum Types with `union`

A `union` carries one of `1..255` mutually exclusive variants, tagged with `ceil(log2(K))` bits (`0` bits if `K == 1`):

```bistro
union Packet {
  Heartbeat;                 // Tag 0: unit variant (0 payload bits!)
  NodeCommand cmd;           // Tag 1: payload variant
  TelemetryFrame telemetry;  // Tag 2: payload variant
}
```

* **Unit variants** (`Heartbeat;`) carry zero payload bits — `Packet::Heartbeat` encodes in just **2 bits** (1 byte `0x00`).
* **Duplicate payload types are allowed** because each variant has a distinct tag (`union Action { ubits4 retry_count; ubits4 channel_id; Done; }`).
* **Non-nullable by default:** A `union` always holds one active variant. Wrap it in `optional Packet` when absence is needed.
* **Union variants accept modifiers:** `optional`, `clamped`, `truncated`, and parenthesized `(optional ...)` / `(clamped ...)` element modifiers on arrays (`sparse` is not needed at the union-variant level because a unit variant can represent the empty case).
* **Strict decode:** Tag values `>= K` (e.g. `3` in a 3-variant union) fail with `InvalidTag`.

---

## 8. Field & Element Modifiers (`optional`, `sparse`, `clamped`, `truncated`)

BISTRO has four orthogonal modifiers that compose cleanly and can appear in any order within a modifier group.

### `optional` — Presence Bit

Prepends a 1-bit presence flag: `0` = absent (`nullopt`/`null`/`None`), `1` + `T` = present.

```bistro
optional ImuVec accel; // 1 bit when absent, 1 + 30 = 31 bits when present
```

Use `optional` when "absent" and "zero" mean different things (for example, "IMU not fitted" vs. "IMU reading `(0, 0, 0)`"), or to suppress a non-zeroable field like a `union` or `int<10, 20>`.

### `sparse` — Per-Element 1-Bit Zero Flag

Prepends a 1-bit zero flag to a scalar or to **each element** of an array: `0` = zero, `1` + non-zero `T`.

```bistro
sparse int16 mem_allocs[..16]; // Each zero element costs 1 bit instead of 8 bits!
sparse uint32 error_code;      // 1 bit when 0, 1 + 8..36 bits when non-zero (even inside a struct)
```

Why is `sparse` so effective on arrays? Imagine a 16-element array of `int16` deltas where 13 entries are `0` and 3 entries are small non-zero values:

* Without `sparse`: `5 (len) + 16 × 8 = 133 bits` (17 B).
* With `sparse`: `5 (len) + 13 × 1 + 3 × (1 + 8) = 45 bits` (6 B) — nearly 3× smaller!

Rule: `sparse` requires the base element type `T` to be zeroable with `base_zero_bits(T) >= 2`, and is disallowed on `bytes`, `string`, and `ascii`. Non-zeroable types (such as `int<10, 20>`, or `qnorm`/`fixed` without an exact grid `0.0`) are rejected at compile time.

### `clamped` — Saturate Instead of Failing Encode

By default, out-of-range values return `OutOfRange` on encode so bugs surface immediately. Adding `clamped` saturates out-of-range values to the type's valid bounds instead:

* Allowed on `ubitsW`, `sbitsW`, `int<min, max>`, `qnormW<min, max>`, `fixed<min, max, step>`, and `ascii` (replaces non-printable/non-ASCII codepoints with `'?'`), plus arrays/`optional`/`sparse` thereof.
* `NaN` on `qnorm` / `fixed` is **still rejected** with `OutOfRange` (clamping `NaN` would silently invent a number).
* Because `clamped` does not change the wire format, it does **not** affect `SchemaHash`.

### `truncated` — Trim Over-Length Containers on Encode

Allowed at the container level on bounded `[..Max]` fields (arrays, `bytes`, `string`, `ascii`). Instead of failing encode when `len > Max`, `truncated` emits the first `Max` elements (or the longest valid UTF-8 prefix `<= Max` bytes for `string` and `ascii`). Like `clamped`, it does **not** affect `SchemaHash`.

### Parenthesized Element Modifiers on Arrays

In the flat syntax `mod1 mod2 T items[..Max];`:
* `optional` and `truncated` apply to the **array container**.
* `sparse` and `clamped` apply to **each element**.

What if you want an array *whose individual elements* are `optional`, or an `optional` array of `optional` `sparse` elements? Parenthesize the element type:

```bistro
message SensorBatch {
  // 1. Always-present bounded array of optional 7-bit readings:
  //    element None = [0] (1b), Some(v) = [1][v (7b)] (8b)
  (optional ubits7) readings[..8];

  // 2. Optional array of optional, sparse 7-bit readings:
  //    array None = [0]
  //    array Some -> [1][len][elem...] where:
  //      elem None    = [0]        (1 bit)
  //      elem Some(0) = [1][0]     (2 bits)
  //      elem Some(x) = [1][1][x]  (9 bits)
  optional (optional sparse ubits7) opt_readings[..8];

  // 3. Truncated array of optional clamped fixed-point cell voltages:
  truncated (optional clamped fixed<0.0, 5.0, 0.05>) cell_v[..8];
}
```

Parenthesized element modifiers work on any `T[N]` or `T[..Max]` array (excluding `bytes`, `string`, `ascii`).

---

## 9. Wire Directives (`reserved`, `align`, `bit`, `byte`)

Wire directives live inside `struct` and `message` bodies, emit **no host struct fields**, and let BISTRO match existing hardware registers, RF frames, or future-proof reserved slots:

```bistro
const SYNC_A = 0xAA;

struct HardwareFrame {
  byte SYNC_A, 0b0101_0101; // 2 constant bytes: 0xAA, 0x55 (verified on decode!)
  bit 1, 0;                 // 2 constant bits (LSB-first): bit 0 = 1, bit 1 = 0
  ubits4 version;           // 4-bit version field
  reserved 2;               // 2 zero bits (verified zero on decode!)
  uint16 payload_id;        // variable-length 8..18 bits
  align 8;                  // pad 0..7 zero bits to next 8-bit boundary from packet start
  bytes raw_data[4];        // guaranteed byte-aligned on the wire!
}
```

Details to remember:

* **`reserved N;`** (`1 <= N <= 64`): writes `N` zero bits; non-zero on decode → `InvalidPadding`.
* **`align A;`** (`A` in `{2, 4, 8, 16, 32, 64}`): writes `(A - (bit_pos % A)) % A` zero bits relative to the **start of the packet**; non-zero on decode → `InvalidPadding`.
* **`bit b0, b1, ...;`** and **`byte v0, v1, ...;`**: each item is a literal or `const` (`0..1` for `bit`, `0..255` for `byte`). Any mismatch on decode returns `InvalidConstant`.
* **Put leading sync words in a `struct`, not a `message`:** A `message` with `M >= 1` maskable fields writes its 1-bit mode header at **bit 0** before any body member. If you want fixed sync bytes at bit 0, wrap the `message` or `union` inside an outer `struct` (as shown in Section 13). `bistroc.py` warns if a `bit`/`byte` directive leads a masked `message`.
* **Non-zero wire constants prevent zero-suppression:** Any `struct` or `message` containing a non-zero `bit 1` or `byte != 0x00` is marked non-zeroable so constant framing bytes are never silently omitted (unless explicitly wrapped in `optional`).

---

## 10. Versioning with `SchemaHash`

Because BISTRO omits field tags on the wire, both peers must agree on the schema. Every compiled file exposes:

* A **unit `SchemaHash`** covering all types in the file and its imports.
* A **per-type `SchemaHash`** covering type `T` and all types transitively reachable from `T`.

`SchemaHash` is a deterministic 32-bit **FNV-1a** hash over the canonical AST:

* **Changes the hash:** renaming types/fields/variants/enums/flags, reordering fields, changing bit widths, ranges, `qnorm`/`fixed` bounds or steps, adding/removing `optional`/`sparse`/`reserved`/`align`/`bit`/`byte`.
* **Does NOT change the hash:** whitespace, comments, `const` alias names (values are resolved), top-level declaration order, `import` structure, `clamped`, and `truncated`.

**Recommended pattern:** Exchange `SchemaHash` once during BLE/UART/CAN session setup (or burn it into a firmware version struct). If both sides match, every subsequent packet travels with zero schema-tag overhead.

---

## 11. Strict Validation & Error Handling

Every target language reports the exact same 10 error codes:

| Error | When it happens |
| :--- | :--- |
| `Ok` | Success |
| `BufferTooSmall` | Output buffer cannot hold the encoded packet |
| `OutOfRange` | Encode value outside type/range/enum/flags/capacity bounds, `NaN` on `qnorm`/`fixed`, invalid UTF-8/ASCII, or decode out-of-bounds `int<min, max>` / `fixed` / `qnorm` (`-2^(W-1)`) / `flags` / UTF-8 / ASCII |
| `UnexpectedEof` | Input slice ends before the packet finishes decoding |
| `InvalidPadding` | Non-zero bits found in final byte end-padding, `reserved N`, or `align A` |
| `InvalidEnum` | Decoded integer does not match any enumerator of the `enum` |
| `InvalidTag` | Decoded `union` tag is `>= K` |
| `InvalidLength` | Decoded bounded array/`bytes`/`string`/`ascii` length exceeds `Max` |
| `InvalidVarint` | Decoded Bounded LEB128 varint is overlong (non-canonical trailing zero chunk) |
| `InvalidConstant` | Decoded `bit` or `byte` wire constant does not match the schema |

---

## 12. Compiling & Using Generated Code

Compile any schema with `tools/bistroc.py` (Python 3 standard library only):

```sh
python3 tools/bistroc.py rover_link.bistro -I ./schemas --print-info --Werror --clang-format \
  --cpp-out gen/cpp \
  --csharp-out gen/cs \
  --js-out gen/js \
  --python-out gen/py
```

Useful compiler flags:

* `--print-info`: prints `SchemaHash`, `MaxBits`, `MaxBytes`, and mask width for every type.
* `--pack-layout`: reorders generated C++ host struct fields by descending alignment to minimize RAM padding (wire order is unaffected; default preserves schema declaration order for C++23 designated initializers).
* `--clang-format`: formats generated C++ headers.
* `--Werror`: turns naming and leading-constant warnings into errors.

### C++23 Highlights

* **Zero heap, no exceptions, no RTTI:** `bistro::encode(val, span)` returns `std::expected<size_t, bistro::error>`; `bistro::decode(span, out)` returns `std::expected<size_t, bistro::error>`.
* **Exact stack buffers:** `std::array<uint8_t, bistro::traits<T>::max_bytes> wire{};`
* **Exhaustive union matching:** Generated unions inherit from `bistro::union_of`, provide `make_<variant>(...)` factories, and support compile-time exhaustive `bistro::match` (with optional `bistro::otherwise_t`):

```cpp
const Payload pkt = Payload::make_cmd( DriveCommand{ .seq = 12, .mode = DriveMode::MANUAL, .throttle_pct = 50.0f } );

const uint8_t seq = bistro::match(
	pkt,
	[]( bistro::union_tag<Payload::Tag::Heartbeat> ) { return uint8_t{ 0 }; },
	[]( const DriveCommand& c ) { return c.seq; },
	[]( bistro::otherwise_t ) { return uint8_t{ 255 }; } );
```

* **Flash-size control:** By default, each type instantiates only the interpreter features it actually uses (`own_features`). When compiling dozens of message types into one firmware image, `#define BISTRO_FEATURES kUnitFeatures` before including `<bistro/bistro.hpp>` to share a single codec engine instantiation across all types.
* **CMake helper:** `bistro_generate_cpp(TARGET firmware SCHEMAS schemas/rover_link.bistro INCLUDE_DIRS schemas)`.

### C# (.NET 8+), JavaScript (ESM), and Python 3.11+

* **C#:** Zero-allocation `struct` codecs with `stackalloc byte[T.MaxBytes]`, `tx.Encode(wire, out int written)`, `T.Decode(wire[..written], out var rx, out int read)`, `BistroRepeated` / `BistroBytes` / `BistroString` backed by `[InlineArray]`, and overlapped explicit-layout unions (`Payload.FromHeartbeat()`, `Payload.FromCmd(cmd)`).
* **JavaScript:** ES modules (`tx.encode()` → `Uint8Array`, `tx.encodeInto(buf)`, `T.decode(bytes)` → `{ value, bytesRead }`). Integers wider than 53 bits and `flags` with `W >= 32` use `BigInt`.
* **Python:** Zero-dependency `@dataclass` + `IntEnum`/`IntFlag` (`tx.encode()` → `bytes`, `T.decode(raw)` → `(value, bytes_read)`).

---

## 13. Putting It All Together: A Multi-File Rover Link Protocol

Here is a complete two-file protocol that puts almost every BISTRO feature to work — multi-file `import`, `const`, `enum`, `flags`, `struct` sync framing with `byte`/`bit`, adaptive `message`s, `qnorm`, `fixed`, `int<min, max>`, Bounded LEB128, `sparse` arrays, parenthesized `truncated (optional clamped ...)`, `ascii`, `align`, `reserved`, and a `union` payload:

```bistro
// common.bistro
syntax = "bistro1";
package rover.common;

const MAX_SAMPLES = 8;

struct Vec3 {
  qnorm10<-1.0, 1.0> x;
  qnorm10<-1.0, 1.0> y;
  qnorm10<-1.0, 1.0> z;
}
```

```bistro
// rover_link.bistro
syntax = "bistro1";
package rover.link;

import "common.bistro";

const SYNC_BYTE = 0xA5;
const MAX_LABEL = 16;

enum DriveMode : ubits3 {
  IDLE = 0;
  MANUAL = 1;
  AUTONOMOUS = 2;
  RETURN_HOME = 3;
  ESTOP = 4;
}

flags HealthFlags : ubits4 {
  BATTERY_OK = 0;
  IMU_OK = 1;
  GPS_LOCK = 2;
  OVER_TEMP = 3;
}

message DriveCommand {
  ubits6 seq;
  bool horn;
  DriveMode mode;
  clamped qnorm8<-1.0, 1.0> steer;
  clamped fixed<0.0, 100.0, 0.5> throttle_pct;
}

message RoverTelemetry {
  uint16 uptime_s;
  HealthFlags health;
  int<-40, 85> board_temp_c;
  optional rover.common.Vec3 accel;
  sparse int16 wheel_rpm[4];
  truncated (optional clamped fixed<0.0, 5.0, 0.05>) cell_v[..rover.common.MAX_SAMPLES];
  clamped truncated ascii status_tag[..MAX_LABEL];
  align 8;
  reserved 8;
}

union Payload {
  Heartbeat;
  DriveCommand cmd;
  RoverTelemetry telemetry;
}

struct WireFrame {
  byte SYNC_BYTE;    // 0xA5 sync byte at bit 0 (checked on decode)
  bit 0, 1;          // 2-bit protocol version constant
  ubits6 node_id;    // 0..63 (completes byte 1 cleanly!)
  Payload payload;   // 2-bit tag + active variant
}
```

Compiling with `python3 tools/bistroc.py rover_link.bistro -I . --print-info`:

```text
Package:    rover.link
SchemaHash: 0x023F2CE5
  struct  rover.common.Vec3                hash=0x07648C70 max=30b (4B)
  enum    rover.link.DriveMode             hash=0xA864F5EC max=3b (1B)
  flags   rover.link.HealthFlags           hash=0x928E21D1 max=4b (1B)
  message rover.link.DriveCommand          hash=0x84B242FB max=27b (4B, mask=4b)
  message rover.link.RoverTelemetry        hash=0x8636045D max=336b (42B, mask=6b)
  union   rover.link.Payload               hash=0x0C81897A max=336b (42B)
  struct  rover.link.WireFrame             hash=0x023F2CE5 max=352b (44B)
```

Notice how tightly real packets pack on the wire:

* **`WireFrame` + `Heartbeat`** (`node_id = 7`): **3 bytes** (`A5 1E 00`).
* **`WireFrame` + active `DriveCommand`** (`seq=12, mode=MANUAL, steer=0.25, throttle_pct=50.0`): **6 bytes** (`A5 1E 61 04 84 0C`) — fits inside a single 8-byte CAN 2.0 frame.
* **`WireFrame` + idle `DriveCommand`** (`seq=13`, all other fields zero): **4 bytes** (`A5 1E 8D 06`) — Mode `1` suppresses `mode`, `steer`, and `throttle_pct` automatically.

### Iterating on Bit Budgets

To experiment interactively as you design a schema:

* **In the browser:** open **[p-i-n.github.io/bistro](https://p-i-n.github.io/bistro/)** (or local `tools/playground.html`) to edit schemas, encode payloads, and compare `Auto` vs. `Force Mode 0` / `Force Mode 1` bit-by-bit.
* **In VS Code:** use the BISTRO extension (`editors/vscode/`) for live multi-file diagnostics, per-declaration bit-budget CodeLens, expandable per-field bit hints, quantization hover cards, and the embedded Bitstream Inspector.
