# BISTRO v1 Specification

**BISTRO** (*Bit-Stream Objects*) — A compact, bit-packed serialization DSL for tiny payloads with matching schemas on both ends.

## 1. Grammar (`.bistro`)

```ebnf
file          = "syntax" "=" "\"bistro1\"" ";"
                "package" ident { "." ident } ";"
                { "import" string ";" }
                { decl } ;

decl          = const_decl | enum_decl | flags_decl | struct_decl | message_decl | union_decl ;
const_decl    = "const" ident "=" [ "-" ] uint ";" ;
enum_decl     = "enum" ident ":" enum_type "{" { ident "=" [ "-" ] uint ";" } "}" ;
enum_type     = ubits_type | sbits_type
              | "uint8" | "uint16" | "uint32" | "uint64"
              | "int8"  | "int16"  | "int32"  | "int64" ;
flags_decl    = "flags" ident ":" flags_type "{" { ident "=" uint ";" } "}" ;
flags_type    = ubits_type | "uint8" ;

struct_decl   = "struct" ident "{" { struct_member } "}" ;
message_decl  = "message" ident "{" { struct_member } "}" ;
struct_member = reserved_decl | align_decl | bit_decl | byte_decl | field ;
reserved_decl = "reserved" uint ";" ;
align_decl    = "align" uint ";" ;
bit_decl      = "bit" int_arg { "," int_arg } ";" ;
byte_decl     = "byte" int_arg { "," int_arg } ";" ;

field          = { field_mod } base_type ident [ array_suffix ] ";"
               | { array_mod } "(" { elem_mod } base_type ")" ident array_suffix ";" ;
field_mod      = "optional" | "sparse" | "clamped" | "truncated" ;
array_mod      = "optional" | "truncated" ;
elem_mod       = "optional" | "sparse" | "clamped" ;

union_decl     = "union" ident "{" { union_variant } "}" ;
union_variant  = ident ";"
               | { union_mod } base_type ident [ array_suffix ] ";"
               | { array_mod } "(" { union_elem_mod } base_type ")" ident array_suffix ";" ;
union_mod      = "optional" | "clamped" | "truncated" ;
union_elem_mod = "optional" | "clamped" ;

array_suffix  = "[" ( bound | ".." bound ) "]" ;
bound         = uint | qual_ident ;
number        = [ "-" ] ( float | uint ) ;
int_arg       = [ "-" ] uint | qual_ident ;

base_type     = "bool" | ubits_type | sbits_type
              | "uint8" | "uint16" | "uint32" | "uint64"
              | "int8"  | "int16"  | "int32"  | "int64"
              | "float16" | "float" | "double"
              | int_range_type | qnorm_type | fixed_type
              | "bytes" | "string" | "ascii" | qual_ident ;

ubits_type     = "ubits1" .. "ubits64" ;
sbits_type     = "sbits2" .. "sbits64" ;
int_range_type = "int" "<" int_arg "," int_arg ">" ;
qnorm_type     = ( "qnorm2" .. "qnorm24" ) "<" number "," number ">" ;
fixed_type     = "fixed" "<" number "," number "," number ">" ;
```

**Static Rules:**
* Declaration order is wire order (no field numbers). Comments: `//` and `/* ... */`.
* No cyclic types (`MaxBits` is always finite) and no cyclic imports. Imports are non-transitive (referenced types and `const` bounds must be declared in the current file or a direct `import`).
* `const`: compile-time 64-bit integer constant (`[-2^63, 2^64 - 1]`); integer literals support decimal, hexadecimal (`0x...`), and binary (`0b...`) with optional `_` digit separators; usable as an array bound (`1..254`), `int<min, max>` bound, or `bit`/`byte` constant value.
* `uint8` / `int8` are exact aliases for fixed 8-bit `ubits8` / `sbits8`.
* `bytes`, `string`, and `ascii` require `[N]` or `[..Max]` (`1 <= N, Max <= 254`), where `N` and `Max` are always **byte** capacities (UTF-8 byte length for `string` and `ascii`). `bytes` is wire-identical to `ubits8` arrays.
* `enum`: explicit integer underlying type (`ubits1..ubits64`, `sbits2..sbits64`, `uint8`/`16`/`32`/`64`, `int8`/`16`/`32`/`64`); `>= 1` enumerators; unique values within the underlying type's range (negative values allowed for signed types); MUST define an enumerator with value `0`.
* `flags`: explicit unsigned underlying type (`ubits1..ubits64`, `uint8`); `>= 1` entries; unique names; unique bit indices in `0 .. W - 1`. `valid_mask = sum(1 << idx)`.
* `int<min, max>`: `min < max`; `W = ceil(log2(max - min + 1))` MUST satisfy `1 <= W <= 64`. If `min < 0`, `max <= 2^63 - 1`; if `min >= 0`, `max <= 2^64 - 1`.
* `qnormW<min, max>`: `W` in `2..24`; `f32(min) < f32(max)` (both finite).
* `fixed<min, max, step>`: `step > 0`, `min < max`; using exact decimal arithmetic, `steps = (max - min) / step` MUST be an exact integer with `1 <= steps <= 2^24 - 1`; `W = ceil(log2(steps + 1))` in `1..24`.
* `reserved N;`: `1 <= N <= 64`. `align A;`: `A` in `{2, 4, 8, 16, 32, 64}`. `bit b0, b1, ...;`: `>= 1` items, each literal or `const` in `0..1`. `byte v0, v1, ...;`: `>= 1` items, each literal or `const` in `0..255`. Allowed anywhere in `struct` and `message`; emit no host struct fields. *(Note: in a `message` with `M >= 1` maskable fields, the `mode` header bit is emitted at wire bit 0 before any body member; compilers warn when `bit`/`byte` leads such a `message`, recommending `struct` for fixed bit-0 framing.)*
* `struct` / `message`: max **32 named fields** and max **64 total members** (including `reserved`/`align`/`bit`/`byte`, where a comma-separated `bit` or `byte` directive counts as 1 member while all its bits count toward `MaxBits <= 2032`). `union`: `1 <= K <= 255` variants (unit variants like `Ping;` take 0 payload bits).
* Modifiers (`optional`, `sparse`, `clamped`, `truncated`) may appear in any order without duplicates within each modifier group:
  * In the flat form `{ mod } base_type ident [ array_suffix ];`, `optional` and `truncated` apply to the field/array container, while `sparse` and `clamped` apply per element.
  * On `T[N]` / `T[..Max]` arrays (excluding `bytes`, `string`, `ascii`), parenthesizing the element type `array_mods (elem_mods T) ident[...];` explicitly separates array-level modifiers (`optional`, `truncated`) from per-element modifiers (`optional`, `sparse`, `clamped`) — e.g. `(optional ubits7) foo[..8];`, `optional (optional ubits7) foo[..8];`, and `optional (optional sparse ubits7) foo[..8];`.
  * `sparse` applies per element on scalars and `T[N]`/`T[..Max]` arrays (`struct`/`message` fields), and requires the base element `T` (excluding `bytes`, `string`, `ascii`, which disallow `sparse`) to have `can_be_zero == true` and `base_zero_bits(T) >= 2`.
  * `optional` and `sparse` may combine at the scalar/element level (`0` = absent [1b], `10` = present & zero [2b], `11` + base `T` = present & non-zero) as well as across array + element levels.
  * `clamped` is allowed only on `ubitsW`, `sbitsW`, `int<min, max>`, `qnormW<min, max>`, `fixed<min, max, step>`, `ascii` (and arrays/`optional`/`sparse` thereof).
  * `truncated` is allowed only at the array/field level on bounded `[..Max]` fields (arrays, `bytes`, `string`, `ascii`).
* Array bounds `1 <= N, Max <= 254`; array element types MUST have `MaxBits >= 1`.
* **Packet size cap:** Every `struct`, `message`, and `union` MUST satisfy `MaxBytes <= 254` (`MaxBits <= 2032`), ensuring every encoded payload fits in a 1-byte `uint8_t` length prefix and a single 254-byte COBS block (`<= 256` framed wire bytes including code byte and `0x00` delimiter).

---

## 2. Bitstream & Framing

* **Bit order:** LSB-first within bytes (bit 0 = `0x01`, bit 7 = `0x80`); multi-bit values packed LSB-first. No byte alignment between fields or nested types unless explicit `reserved` / `align` members are used.
* **Host endianness:** Little-endian hosts only (big-endian platforms are not supported).
* **End padding:** Encoder pads the final partial byte with `0` bits. Decoder **MUST reject** non-zero padding (`InvalidPadding`).
* **Trailing bytes:** Decoder consumes `ceil(bits_read / 8)` bytes and returns `bytes_read` (extra trailing bytes are allowed for framing/streaming).

---

## 3. Type Wire Encodings

| Type | Bits | Encoding |
| :--- | :--- | :--- |
| `bool` | 1 | `0` = false, `1` = true |
| `ubitsW` / `uint8` | `W` / 8 | Unsigned `[0, 2^W - 1]`, LSB-first; out of range on encode → `OutOfRange` (or clamp if `clamped`) |
| `sbitsW` / `int8` | `W` / 8 | Two's complement `[-2^(W-1), 2^(W-1) - 1]`, LSB-first, sign-extended on decode; out of range on encode → `OutOfRange` (or clamp if `clamped`) |
| `int<min, max>` | `ceil(log2(max - min + 1))` | Unsigned offset `v - min` in `W` bits; decode rejects `raw > max - min` → `OutOfRange` (§3.2) |
| `uint16` / `uint32` / `uint64` | 8..18 / 8..36 / 8..72 | **Bounded LEB128** (§3.1) |
| `int16` / `int32` / `int64` | 8..18 / 8..36 / 8..72 | **ZigZag** `((v << 1) ^ (v >> (W - 1)))` → **Bounded LEB128** (§3.1) |
| `float16` / `float` / `double` | 16 / 32 / 64 | IEEE 754 binary16/32/64 raw bits, LSB-first |
| `qnormW<min, max>` | `W` (`2..24`) | Normalized `[min, max]` quantized to `W` bits (§3.3) |
| `fixed<min, max, step>` | `ceil(log2(steps + 1))` | Linearly quantized `[min, max]` with exact `step` (§3.4) |
| `enum : T` | Same as `T` | Encoded as its underlying integer type `T`; undefined value on encode → `OutOfRange`, on decode → `InvalidEnum` |
| `flags : ubitsW` | `W` | Unsigned bitmask `ubitsW`; undefined bits `(raw & ~valid_mask) != 0` on encode or decode → `OutOfRange` |
| `bytes` (`[N]` / `[..Max]`) | `8 * N` / `len_bits + 8 * len` | Identical to `ubits8` arrays |
| `string` (`[N]` / `[..Max]`) | `8 * N` / `len_bits + 8 * len` | Valid UTF-8 bytes; invalid UTF-8 → `OutOfRange`; `truncated` cuts on UTF-8 codepoint boundary (`<= Max` bytes) |
| `ascii` (`[N]` / `[..Max]`) | `7 * N` / `len_bits + 7 * len` | Printable ASCII `0x20..0x7E` as `ubits7` per char; `N` and `Max` are UTF-8 byte capacities (§3.5) |
| `T[N]` | `N * bits(elem)` | `N` elements inline, 0 length bits |
| `T[..Max]` *(normal)* | `ceil(log2(Max + 1)) + len * bits(elem)` | `len` (`0..Max`), then `len` elements; `len > Max` → `InvalidLength` (`truncated` clamps `len` to `Max` on encode) |
| `optional T` / `(optional T)` | `1` or `1 + bits(T)` | `0` (absent), or `1` + encoded `T` (per-element on `(optional T)[N]`/`[..Max]`; combines with element `sparse` as `0`=absent, `10`=Some(0), `11`+`T`) |
| `sparse` *(element modifier)* | `1` or `1 + bits(elem)` | Per-element `0` (zero value) or `1` + encoded base element (arrays encode `len` + per-element `sparse` elements) |
| `reserved N` | `N` | `N` zero bits; non-zero on decode → `InvalidPadding` |
| `align A` | `0 .. A - 1` | `(A - (bit_pos & (A - 1))) & (A - 1)` zero bits relative to packet start; non-zero on decode → `InvalidPadding` |
| `bit b0, ...` | `K` | `K` sequential LSB-first constant bits (`0` or `1`); mismatch on decode → `InvalidConstant` |
| `byte v0, ...` | `8 * K` | `K` sequential 8-bit LSB-first constant bytes (`0x00..0xFF`); mismatch on decode → `InvalidConstant` |
| `struct` | `sum(bits(member_i))` | **0 header bits**; members inline in declaration order |
| `union` (`K` variants) | `ceil(log2(K)) + bits(V_i)` | Tag `0..K-1` (0 bits if `K == 1`) + active payload; tag `>= K` → `InvalidTag` |
| `message` | See §4 | **1-bit header** + zero-suppression mask (omitted if `M == 0`) |

### 3.1 Bounded LEB128 (`uint16`, `uint32`, `uint64`)
For a `W`-bit unsigned value (`W` in `{16, 32, 64}`), `max_chunks = ceil(W / 7)` (`3` for `16b`, `5` for `32b`, `9` for `64b`) and `rem_bits = W - 7 * (max_chunks - 1)` (`2` for `16b`, `4` for `32b`, `8` for `64b`):
1. For `chunk = 0 .. max_chunks - 2`:
   * If `u < 128`: write 8 bits `(u & 0x7F)` (MSB `0`) and stop.
   * Else: write 8 bits `((u & 0x7F) | 0x80)` (MSB `1`), set `u >>= 7`, and continue.
2. At `chunk = max_chunks - 1`: write the remaining `rem_bits` bits of `u` directly (**no continuation bit**).

| Type | `max_chunks` | Chunk bit sizes | Total bits |
| :--- | :--- | :--- | :--- |
| `uint16` / `int16` | 3 | `8` / `8` / `2` | **8** / **16** / **18** |
| `uint32` / `int32` | 5 | `8` / `8` / `8` / `8` / `4` | **8** / **16** / **24** / **32** / **36** |
| `uint64` / `int64` | 9 | `8` × 8 + `8` | **8** .. **72** |

**Canonical check:** On decode, if `chunk > 0` and the final chunk's data bits are `0`, return `InvalidVarint`.

### 3.2 Constrained Integers (`int<min, max>`)
Let `span = max - min` and `W = ceil(log2(span + 1))`.
* **Encode:** If `v < min` or `v > max`: clamp to `[min, max]` if `clamped`, else return `OutOfRange`. Write `uint64(v - min)` in `W` bits.
* **Decode:** Read `W` bits as `raw`. If `raw > span`, return `OutOfRange`; else `v = min + raw`.

### 3.3 Quantized Normalized Floats (`qnorm2..24<min, max>`)
Host fields always bind to 32-bit `float` (matching the 24-bit wire cap and IEEE 754 binary32's 24-bit significand); `double` is used only for intermediate quantization/dequantization arithmetic. Let `min_f = f32(min)`, `max_f = f32(max)`, `min_d = double(min_f)`, `max_d = double(max_f)`. Reject `NaN` with `OutOfRange` (even when `clamped`). Otherwise, if `x < min_f` or `x > max_f`: clamp to `[min_f, max_f]` if `clamped`, else return `OutOfRange`.
* **Symmetric (`min_f == -max_f`):** `M = 2^(W-1) - 1`, `has_exact_zero = true`, `q_zero = 0`.
  * Encode: `qa = clamp(floor((|double(x)| / max_d) * M + 0.5), 0, M)`, `q = (x < 0) ? -qa : qa` written as `sbitsW`.
  * Decode: reject `q == -2^(W-1)` (`OutOfRange`). Return `+0.0f` for `q == 0`, `max_f` for `q == M`, `-max_f` for `q == -M`, else `float((double(q) / double(M)) * max_d)`.
* **Asymmetric (`min_f != -max_f`):** `M = 2^W - 1`. Using the exact rational values of `min_f` and `max_f`, `has_exact_zero = (min_f <= 0 <= max_f) && (((-min_f) * M) / (max_f - min_f) is an exact integer)`, with `q_zero = ((-min_f) * M) / (max_f - min_f)` when `has_exact_zero` (`0` if `min_f == 0`, `M` if `max_f == 0`).
  * Encode: `q = clamp(floor(((double(x) - min_d) / (max_d - min_d)) * M + 0.5), 0, M)` written as `ubitsW`.
  * Decode: return `min_f` for `q == 0`, `max_f` for `q == M`, `+0.0f` when `has_exact_zero && q == q_zero`, else `float(min_d + (double(q) / double(M)) * (max_d - min_d))`.

### 3.4 Linearly Scaled Fixed-Point (`fixed<min, max, step>`)
Host fields always bind to 32-bit `float`; `double` is used only for intermediate quantization/dequantization arithmetic. Let `steps = (max - min) / step` (exact integer in `1 .. 2^24 - 1`) and `W = ceil(log2(steps + 1))`. Let `min_d = double(min)`, `max_d = double(max)`, `step_d = double(step)`, `min_f = f32(min_d)`, `max_f = f32(max_d)`, and using exact decimal arithmetic `has_exact_zero = (min <= 0 <= max) && ((-min) % step == 0)` with `q_zero = (-min) / step` when `has_exact_zero`.
* **Encode:** Reject `NaN` (`OutOfRange`). Clamp or reject out-of-`[min_f, max_f]`. `q = clamp(floor((double(x) - min_d) / step_d + 0.5), 0, steps)` written in `W` bits.
* **Decode:** Read `W` bits as `q`; if `q > steps` return `OutOfRange`. Return `min_f` for `q == 0`, `max_f` for `q == steps`, `+0.0f` when `has_exact_zero && q == q_zero`, else `float(min_d + double(q) * step_d)`.

### 3.5 Printable ASCII (`ascii`)
`N` and `Max` on `ascii[N]` and `ascii[..Max]` are **UTF-8 byte** capacities (`1..254` bytes, matching `string[N]` and `string[..Max]`).
* **Encode:** Input MUST be valid UTF-8 (invalid UTF-8 returns `OutOfRange`).
  * `ascii[N]`: input MUST be `N` UTF-8 bytes and `N` Unicode codepoints (i.e. `N` single-byte codepoints `0x00..0x7F`); otherwise return `OutOfRange`.
  * `ascii[..Max]`: if `truncated` and UTF-8 byte length `> Max`, truncate on a UTF-8 codepoint boundary to `<= Max` bytes (identical to `truncated string[..Max]`); otherwise if UTF-8 byte length `> Max`, return `OutOfRange`. Write codepoint count `len` (`0..Max`, or `len - 1` when masked in Mode `1`) in `len_bits`.
  * For each Unicode codepoint `cp`: if `0x20 <= cp <= 0x7E`, write 7 bits `cp`; else if `clamped`, write 7 bits `0x3F` (`'?'`); else return `OutOfRange`.
* **Decode:** Read `len` (`N` for `ascii[N]`) 7-bit values (`len > Max` → `InvalidLength`); if any value is `< 0x20` or `> 0x7E`, return `OutOfRange` (producing `len` printable ASCII bytes).

---

## 4. `message` Zero-Suppression

A named field (`M <= 32` total) is **maskable** iff it can be zero **and** its zero representation in Mode `0` takes `>= 2` bits. Non-maskable members include `reserved`, `align`, `bit`, `byte`, `bool`, `ubits1`, `enum : ubits1`, `optional T`, scalar `sparse T` (`zero_bits == 1`), `T[..1]`, `bytes[..1]`, `string[..1]`, `ascii[..1]`, 0/1-bit `struct`/`message`/`T[N]`, and non-zeroable types. *(Bounded `sparse T[..Max]` / `(optional T)[..Max]` with `Max >= 2` and fixed `sparse T[N]` / `(optional T)[N]` with `N >= 2` have `zero_bits >= 2` and remain maskable.)*

*(If `M == 0`, omit the 1-bit header; wire-identical to `struct`.)*

**Zero definition:**
* `ubitsW`, `sbitsW`, varints, `enum`, `flags`: `== 0` (after clamping if `clamped`).
* `int<min, max>`: `min <= 0 <= max` and value (after clamping if `clamped`) `== 0`.
* `float16` / `float` / `double`: `== +0.0` or `-0.0` *(suppressed `-0.0` decodes as `+0.0`)*.
* `qnormW<min, max>` / `fixed<min, max, step>`: `has_exact_zero == true` (§3.3, §3.4), non-NaN, and quantized integer `q == q_zero` (after clamping if `clamped`) *(suppressed near-zero values that quantize to `q_zero` decode as `+0.0f`; types without an exact grid zero have `can_be_zero == false`, are non-maskable in `message`, and are rejected by `sparse`)*.
* `T[..Max]` / `bytes[..Max]` / `string[..Max]` / `ascii[..Max]`: `len == 0`.
* `string[N]`: all `N` bytes are `0x00`. *(Fixed `ascii[N]` cannot be zero because `0x00` is non-printable.)*
* `T[N]` / `(optional T)[N]` / `bytes[N]` / `struct` / `message`: all elements/fields are zero (recursively; for `(optional T)[N]`, all `N` elements are absent `nullopt`/`null`), and the `struct`/`message` contains no non-zero `bit` (`1`) or non-zero `byte` (`!= 0x00`) directive (any non-zero `bit`/`byte` makes the enclosing `struct`/`message` non-zeroable so wire constants are never omitted unless wrapped in `optional`).
* `optional T`: absent (`nullopt` / `null`). *(`Some(0)` and `Some([])` are **not** zero.)*

**Wire Modes (when `M > 0`):**
* **Mode `0` (Full):** `0` bit + all members encoded normally (§3).
* **Mode `1` (Masked):**
  * When `M == 1`: `1` bit + **0 mask bits** (`mask` is implicitly `0`: the single maskable field is zero/omitted; non-maskable members written inline).
  * When `M >= 2`: `1` bit + `M`-bit mask (bit `i` = `1` iff maskable field `i` is non-zero), then members in order:
    * **Non-maskable member:** written inline (§3).
    * **Mask bit `0`:** omitted; decoded as zero.
    * **Mask bit `1`:**
      * **Bounded `[..Max]` (`Max >= 2`):** write `len - 1` in `ceil(log2(Max))` bits, then `len` elements; `len > Max` → `InvalidLength`.
      * **All other maskable types:** written normally (§3).

**Selection & Permissive Decode:** Encoder **MUST** emit Mode `1` iff the exact encoded bit length of Mode `1` is strictly less than Mode `0` (measuring exact stream bit positions when `align` is present). To minimize decoder Flash footprint, decoders accept any well-formed Mode `0`, Mode `1`, or `sparse` stream without rejecting redundant mask bits or suboptimal mode selection. `MaxBits` = worst-case Mode `0`; `MaxBytes = ceil(MaxBits / 8)`.

---

## 5. Canonical Schema Fingerprint (`SchemaHash`)

1. Collect the target type set and sort lexicographically by fully qualified name (`pkg.Type`):
   * **Unit `SchemaHash`**: all types declared in the compiled root unit + imports.
   * **Per-Type `SchemaHash`**: `T` plus all types transitively reachable from `T`.
2. Emit canonical UTF-8 descriptors (independent of whitespace, comments, `const` aliases, imports, top-level order, `clamped`, and `truncated`):
   * `E:<fqn>:<uW|sW|vu16|vu32|vu64|vs16|vs32|vs64>:<name>=<val>,...;` *(items sorted ascending by `<val>`)*
   * `F:<fqn>:u<W>:<name>=<bit>,...;` *(items sorted ascending by `<bit>`)*
   * `S:<fqn>:<member>,...;` and `M:<fqn>:<member>,...;` where each `<member>` is `<name>:<type_sig>`, `_res:<N>`, `_aln:<A>`, `_bit:<0|1>+` (e.g. `_bit:101`), or `_byte:0x<hex>` (lowercase 2-digit hex per byte, e.g. `_byte:0xaa55`)
   * `U:<fqn>:<name>:<type_sig|unit>,...;`
   * `<type_sig>` includes `r(<min>,<max>)`, `qn<W>(<min_f32_hex8>,<max_f32_hex8>)`, `fx(<min_dec>,<max_dec>,<step_dec>)`, `str`, `asc`, `F(<fqn>)`, element-level `~` prefix for `sparse` (`~<base>`), `(?...)` around the element before `[N]`/`[..Max]` for element-level `optional` (e.g. `(?u7)[..8]`, `(?~u7)[..8]`), and outermost `?` for field/array `optional` (e.g. `?(?~u7)[..8]`).
3. Hash with **FNV-1a 32-bit** (offset `0x811C9DC5`, prime `0x01000193`).

---

## 6. Errors & Language Bindings

**Errors:** `Ok`, `BufferTooSmall`, `OutOfRange`, `UnexpectedEof`, `InvalidPadding`, `InvalidEnum`, `InvalidTag`, `InvalidLength`, `InvalidVarint`, `InvalidConstant`.

| BISTRO | C++23 (`<bistro/bistro.hpp>`) | C# (.NET 8+, `Bistro`) | Python 3.11+ | JavaScript (ESM) |
| :--- | :--- | :--- | :--- | :--- |
| `bool` | `bool` | `bool` | `bool` | `boolean` |
| `ubits1..64` / `uint8..64` | `uint8_t` / `uint16_t` / `uint32_t` / `uint64_t` | `byte` / `ushort` / `uint` / `ulong` | `int` | `number` (`<=53b`) / `bigint` (`>53b`) |
| `sbits2..64` / `int8..64` | `int8_t` / `int16_t` / `int32_t` / `int64_t` | `sbyte` / `short` / `int` / `long` | `int` | `number` (`<=53b`) / `bigint` (`>53b`) |
| `int<min, max>` | Smallest matching `uint*_t` / `int*_t` | Smallest matching `byte`..`ulong` / `sbyte`..`long` | `int` | `number` (`[-2^53+1, 2^53-1]`) / `bigint` (wider) |
| `float16` / `float` / `double` | `bistro::float16` / `float` / `double` | `Half` / `float` / `double` | `float` | `number` |
| `qnormW<min, max>` / `fixed<min, max, step>` | `float` | `float` | `float` | `number` |
| `flags : ubitsW` | `enum class` + bitwise ops | `[Flags] enum` | `enum.IntFlag` | Frozen bitmask constants (`number` `<=31b` / `bigint` `>=32b`) |
| `T ident[N]` / `T ident[..Max]` | `std::array<T, N>` / `bistro::repeated<T, Max>` *(element `bistro::optional<T>` when `(optional T)`)* | `[InlineArray(N)]` / `BistroRepeated<T, Buf>` *(element `T?` when `(optional T)`)* | `list[T]` *(`list[T \| None]`)* | `Array<T>` *(`Array<T \| null>`)* |
| `bytes ident[N]` / `bytes ident[..Max]` | `std::array<uint8_t, N>` / `bistro::bytes<Max>` | `[InlineArray(N)]` / `BistroBytes<Buf>` | `bytes` | `Uint8Array` |
| `string`/`ascii` (`[N]` / `[..Max]`) | `std::array<char, N>` / `bistro::string<Max>` | `[InlineArray(N)]` / `BistroString<Buf>` | `str` | `string` |
| `optional T` / `sparse T` / `union` | `bistro::optional<T>` / `T` / `struct : bistro::union_of<Tag, T...>` | `T?` / `T` / overlapped tagged `struct` | `T \| None` / `T` / `@dataclass` | `T \| null` / `T` / tagged `class` |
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

flags StatusFlags : ubits8 {
  CHARGING = 0;
  LOW_BATTERY = 1;
  FAULT = 2;
  CALIBRATED = 7;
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
  reserved 2;
  uint8 arg;
  align 8;
}

message TelemetryFrame {
  uint8 frame_id;
  optional ImuVec accel;
  clamped qnorm4<0.0, 1.0> battery;
  clamped fixed<-40.0, 85.0, 0.1> temp_c;
  StatusFlags status_flags;
  sparse uint32 error_code;
  uint32 uptime_s;
  truncated ubits4 rssi_hist[..MAX_RSSI_HIST];
  clamped truncated ascii label[..16];
  string note[..24];
}

union Packet {
  Heartbeat;
  NodeCommand cmd;
  TelemetryFrame telemetry;
}
```
