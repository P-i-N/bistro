#pragma once

#include <bit>
#include <stddef.h>
#include <stdint.h>
#include <type_traits>

#if defined( __OPTIMIZE_SIZE__ ) && ( defined( __GNUC__ ) || defined( __clang__ ) )
#define BISTRO_SIZE_NOINLINE [[gnu::noinline]]
#else
#define BISTRO_SIZE_NOINLINE
#endif

namespace bistro {

////////////////////////////////////////////////////////////////////////////////

/// Error codes of the codec. Functions return them as `std::expected` values.
enum class error : uint8_t
{
	/// encode: the output span is too short.
	BUFFER_TOO_SMALL,
	/// encode/decode: a value is outside its bit-width, normalized range, enum set, or capacity.
	OUT_OF_RANGE,
	/// decode: the input span ends before all required bits are read.
	UNEXPECTED_EOF,
	/// decode: unused padding bits in the final byte are non-zero.
	INVALID_PADDING,
	/// decode: an enum bit pattern is not a defined enumerator.
	INVALID_ENUM,
	/// decode: a union tag is outside `0..K - 1`.
	INVALID_TAG,
	/// decode: a bounded array or bytes length exceeds its maximum bound.
	INVALID_LENGTH,
	/// decode: a prefix varint is non-canonical (uses more bytes than required).
	INVALID_VARINT,
};

////////////////////////////////////////////////////////////////////////////////

/// Empty payload type for unit variants inside a `bistro::union_of`.
struct unit
{
	[[nodiscard]] constexpr bool operator==( const unit& ) const noexcept = default;
};

////////////////////////////////////////////////////////////////////////////////

namespace detail {

[[nodiscard]] constexpr uint16_t float_to_f16_bits( float f ) noexcept
{
	const uint32_t x = std::bit_cast<uint32_t>( f );
	const auto sign = static_cast<uint16_t>( ( x >> 16 ) & 0x8000u );
	const uint32_t exp = ( x >> 23 ) & 0xFFu;
	const uint32_t frac = x & 0x7FFFFFu;

	if ( exp == 0xFFu )
	{
		if ( frac == 0 )
			return static_cast<uint16_t>( sign | 0x7C00u );
		auto nan_frac = static_cast<uint16_t>( frac >> 13 );
		if ( nan_frac == 0 )
			nan_frac = 1;
		return static_cast<uint16_t>( sign | 0x7E00u | nan_frac );
	}

	const int32_t new_exp = static_cast<int32_t>( exp ) - 112;
	if ( new_exp >= 31 )
		return static_cast<uint16_t>( sign | 0x7C00u );

	if ( new_exp <= 0 )
	{
		if ( new_exp < -10 )
			return sign;

		const uint32_t sig = 0x800000u | frac;
		const auto shift = static_cast<uint32_t>( 14 - new_exp );
		const uint32_t half_bit = uint32_t{ 1 } << ( shift - 1 );
		const uint32_t rem_mask = ( uint32_t{ 1 } << shift ) - 1u;
		uint32_t mant = sig >> shift;
		const uint32_t rem = sig & rem_mask;
		if ( rem > half_bit || ( rem == half_bit && ( mant & 1u ) != 0 ) )
			++mant;
		return static_cast<uint16_t>( sign | mant );
	}

	uint32_t mant = frac >> 13;
	const uint32_t rem = frac & 0x1FFFu;
	if ( rem > 0x1000u || ( rem == 0x1000u && ( mant & 1u ) != 0 ) )
	{
		++mant;
		if ( mant == 0x400u )
		{
			if ( new_exp + 1 >= 31 )
				return static_cast<uint16_t>( sign | 0x7C00u );
			return static_cast<uint16_t>( sign | ( static_cast<uint32_t>( new_exp + 1 ) << 10 ) );
		}
	}

	return static_cast<uint16_t>( sign | ( static_cast<uint32_t>( new_exp ) << 10 ) | mant );
}

[[nodiscard]] constexpr float f16_bits_to_float( uint16_t h ) noexcept
{
	const uint32_t sign = static_cast<uint32_t>( h & 0x8000u ) << 16;
	const uint32_t exp = ( h >> 10 ) & 0x1Fu;
	const uint32_t frac = h & 0x3FFu;

	if ( exp == 0 )
	{
		if ( frac == 0 )
			return std::bit_cast<float>( sign );

		const auto shift = static_cast<uint32_t>( std::countl_zero( frac ) ) - 21u;
		const uint32_t m = ( frac << shift ) & 0x3FFu;
		const uint32_t e = 113u - shift;
		return std::bit_cast<float>( sign | ( e << 23 ) | ( m << 13 ) );
	}

	if ( exp == 31 )
	{
		if ( frac == 0 )
			return std::bit_cast<float>( sign | 0x7F800000u );
		return std::bit_cast<float>( sign | 0x7FC00000u | ( frac << 13 ) );
	}

	const uint32_t f_exp = exp + 112u;
	return std::bit_cast<float>( sign | ( f_exp << 23 ) | ( frac << 13 ) );
}

/// Pure-integer IEEE-754 binary32 quantizer for `floor(x * (2^width - 1) + 0.5)` where `abs_bits`
/// is the bit pattern of a non-negative `float` (`0x00000000..0x3F800000` for `[0.0f, 1.0f]`).
/// Returns `-1` when `abs_bits > 0x3F800000u` (`> 1.0f`, `Inf`, `NaN`, or negative sign bit set).
[[nodiscard]] constexpr int32_t quantize_unorm_u( uint32_t abs_bits, uint8_t width ) noexcept
{
	if ( abs_bits > 0x3F800000u )
		return -1;
	const uint32_t m = ( uint32_t{ 1 } << width ) - 1u;
	if ( abs_bits == 0x3F800000u )
		return static_cast<int32_t>( m );
	const uint32_t exp = abs_bits >> 23;
	if ( exp <= 101u )
		return 0; // < 2^-25 => product with (2^24 - 1) is < 0.5
	const uint32_t sig = 0x800000u | ( abs_bits & 0x7FFFFFu );
	const uint32_t shift = 150u - exp; // 24..48
	const uint64_t prod = static_cast<uint64_t>( sig ) * m + ( uint64_t{ 1 } << ( shift - 1u ) );
	return static_cast<int32_t>( prod >> shift );
}

} // namespace detail

/// Portable IEEE 754 binary16 value stored as raw 16-bit representation.
/// Works on freestanding targets without `<stdfloat>`.
struct float16
{
	constexpr float16() noexcept = default;
	constexpr explicit float16( float value ) noexcept : _bits( detail::float_to_f16_bits( value ) ) {}

	[[nodiscard]] static constexpr float16 from_bits( uint16_t raw ) noexcept
	{
		float16 out;
		out._bits = raw;
		return out;
	}

	[[nodiscard]] static constexpr float16 from_float( float value ) noexcept { return float16( value ); }

	[[nodiscard]] constexpr uint16_t to_bits() const noexcept { return _bits; }
	[[nodiscard]] constexpr float to_float() const noexcept { return detail::f16_bits_to_float( _bits ); }
	[[nodiscard]] constexpr explicit operator float() const noexcept { return to_float(); }

	/// `true` for both `+0.0` and `-0.0`.
	[[nodiscard]] constexpr bool is_zero() const noexcept { return ( _bits & 0x7FFFu ) == 0; }

	[[nodiscard]] constexpr bool operator==( const float16& other ) const noexcept
	{
		if ( ( _bits & 0x7FFFu ) > 0x7C00u || ( other._bits & 0x7FFFu ) > 0x7C00u )
			return false;
		return _bits == other._bits || ( ( ( _bits | other._bits ) & 0x7FFFu ) == 0 );
	}

private:
	uint16_t _bits = 0;
};

////////////////////////////////////////////////////////////////////////////////

/// Compile-time metadata for a generated BISTRO enum type `E`.
template <typename E>
struct enum_traits
{
	static_assert( sizeof( E ) == 0,
	               "bistro: no_enum_traits: this enum has no bistro::enum_traits<E>. Generate it with bistroc.py" );
};

template <typename E>
struct enum_traits<const E> : enum_traits<E>
{};

template <typename E>
struct enum_traits<volatile E> : enum_traits<E>
{};

template <typename E>
struct enum_traits<const volatile E> : enum_traits<E>
{};

/// Compile-time metadata and ROM descriptor table for a generated BISTRO `struct`, `message`, or `union` type `T`.
template <typename T>
struct traits
{
	static_assert( sizeof( T ) == 0,
	               "bistro: no_traits: this type has no bistro::traits<T>. Generate it with bistroc.py" );
};

template <typename T>
struct traits<const T> : traits<T>
{};

template <typename T>
struct traits<volatile T> : traits<T>
{};

template <typename T>
struct traits<const volatile T> : traits<T>
{};

////////////////////////////////////////////////////////////////////////////////

namespace detail {

template <typename T, typename... U>
inline constexpr bool is_one_of = ( std::is_same_v<T, U> || ... );

template <typename T>
[[nodiscard]] consteval bool is_standard_integer()
{
	return std::is_integral_v<T> && !std::is_volatile_v<T> &&
	       ( sizeof( T ) == 1 || sizeof( T ) == 2 || sizeof( T ) == 4 || sizeof( T ) == 8 ) &&
	       !is_one_of<std::remove_cv_t<T>, bool, char, wchar_t, char8_t, char16_t, char32_t>;
}

inline constexpr size_t kMaxPacketBytes = 254u;
inline constexpr size_t kMaxPacketBits  = kMaxPacketBytes * 8u;
inline constexpr size_t kMaxFields      = 32u;
inline constexpr size_t kMaxArrayBound  = 254u;

/// Smallest unsigned integer type that holds counts `0..N` (`uint8_t` for BISTRO v1 bounds `1..254`).
template <size_t N>
using count_type_t = std::conditional_t<N <= 255, uint8_t, std::conditional_t<N <= 65535, uint16_t, size_t>>;

/// Returns `ceil(log2(n))` for `n >= 1` (0 when `n <= 1`).
[[nodiscard]] constexpr size_t ceil_log2( size_t n ) noexcept
{
	if ( n <= 1 )
		return 0;
	return static_cast<size_t>( std::bit_width( n - 1 ) );
}

/// Returns `k` (`0..7`) where `n = k + 1` is the minimum byte width needed to represent `value`.
[[nodiscard]] constexpr uint8_t varuint_k( uint64_t value ) noexcept
{
	return static_cast<uint8_t>( static_cast<unsigned>( std::bit_width( value | 1ULL ) - 1 ) >> 3u );
}

/// Returns the encoded bit count of a prefix varint (`max_bytes` in `{2, 4, 8}`).
[[nodiscard]] constexpr size_t varuint_bits( uint64_t value, size_t max_bytes ) noexcept
{
	size_t k = varuint_k( value );
	if ( k >= max_bytes )
		k = max_bytes - 1u;
	const size_t prefix = ( k + 1u < max_bytes ) ? ( k + 1u ) : ( max_bytes - 1u );
	return prefix + 8u * ( k + 1u );
}

[[nodiscard]] constexpr uint64_t zigzag_enc_raw( int64_t v, size_t byte_width ) noexcept
{
	const auto bits = static_cast<unsigned>( byte_width * 8u );
	const uint64_t mask = ( bits >= 64u ) ? ~uint64_t{ 0 } : ( ( uint64_t{ 1 } << bits ) - 1u );
	return ( ( static_cast<uint64_t>( v ) << 1 ) ^ static_cast<uint64_t>( v >> 63 ) ) & mask;
}

[[nodiscard]] constexpr uint64_t zigzag_dec_raw( uint64_t u ) noexcept
{
	return ( u >> 1 ) ^ ( ~( u & 1ULL ) + 1ULL );
}

template <typename Signed>
[[nodiscard]] constexpr std::make_unsigned_t<Signed> zigzag_encode( Signed value ) noexcept
{
	using U = std::make_unsigned_t<Signed>;
	constexpr unsigned shift = sizeof( Signed ) * 8u - 1u;
	return static_cast<U>( ( static_cast<U>( value ) << 1 ) ^ static_cast<U>( value >> shift ) );
}

template <typename Unsigned>
[[nodiscard]] constexpr std::make_signed_t<Unsigned> zigzag_decode( Unsigned value ) noexcept
{
	using S = std::make_signed_t<Unsigned>;
	return static_cast<S>( ( value >> 1 ) ^ static_cast<Unsigned>( ~static_cast<Unsigned>( value & 1u ) + 1u ) );
}

struct union_access;
struct match_access;

} // namespace detail

} // namespace bistro
