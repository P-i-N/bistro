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

static_assert( std::endian::native == std::endian::little, "bistro: only little-endian hosts are supported" );

////////////////////////////////////////////////////////////////////////////////

/// Error codes of the codec. Functions return them as `std::expected` values.
enum class error : uint8_t
{
	/// encode: the output span is too short.
	BUFFER_TOO_SMALL,
	/// encode/decode: a value is outside its bit-width, normalized range, enum set, flags mask, UTF-8/ASCII rules, or capacity.
	OUT_OF_RANGE,
	/// decode: the input span ends before all required bits are read.
	UNEXPECTED_EOF,
	/// decode: unused padding, reserved, or alignment bits are non-zero.
	INVALID_PADDING,
	/// decode: an enum bit pattern is not a defined enumerator.
	INVALID_ENUM,
	/// decode: a union tag is outside `0..K - 1`.
	INVALID_TAG,
	/// decode: a bounded array, bytes, string, or ascii length exceeds its maximum bound.
	INVALID_LENGTH,
	/// decode: a bounded LEB128 varint is non-canonical (final chunk is zero on multi-chunk encoding).
	INVALID_VARINT,
	/// decode: a wire `bit` or `byte` constant did not match its schema value.
	INVALID_CONSTANT,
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

[[nodiscard]] constexpr bool is_f32_nan( float x ) noexcept
{
	return ( std::bit_cast<uint32_t>( x ) & 0x7FFFFFFFu ) > 0x7F800000u;
}

/// Decodes one UTF-8 codepoint starting at `p[i]` and advances `i`. Returns `false` on invalid UTF-8.
[[nodiscard]] constexpr bool utf8_next_cp( const char* p, size_t len, size_t& i, uint32_t& cp ) noexcept
{
	if ( i >= len )
		return false;
	const auto b0 = static_cast<uint8_t>( p[i] );
	if ( b0 <= 0x7Fu )
	{
		cp = b0;
		++i;
		return true;
	}
	if ( b0 >= 0xC2u && b0 <= 0xDFu )
	{
		if ( i + 1u >= len )
			return false;
		const auto b1 = static_cast<uint8_t>( p[i + 1u] );
		if ( ( b1 & 0xC0u ) != 0x80u )
			return false;
		cp = ( static_cast<uint32_t>( b0 & 0x1Fu ) << 6u ) | static_cast<uint32_t>( b1 & 0x3Fu );
		i += 2u;
		return true;
	}
	if ( b0 >= 0xE0u && b0 <= 0xEFu )
	{
		if ( i + 2u >= len )
			return false;
		const auto b1 = static_cast<uint8_t>( p[i + 1u] );
		const auto b2 = static_cast<uint8_t>( p[i + 2u] );
		if ( ( b1 & 0xC0u ) != 0x80u || ( b2 & 0xC0u ) != 0x80u )
			return false;
		if ( b0 == 0xE0u && b1 < 0xA0u )
			return false; // overlong
		if ( b0 == 0xEDu && b1 >= 0xA0u )
			return false; // UTF-16 surrogate
		cp = ( static_cast<uint32_t>( b0 & 0x0Fu ) << 12u ) |
		     ( static_cast<uint32_t>( b1 & 0x3Fu ) << 6u ) |
		     static_cast<uint32_t>( b2 & 0x3Fu );
		i += 3u;
		return true;
	}
	if ( b0 >= 0xF0u && b0 <= 0xF4u )
	{
		if ( i + 3u >= len )
			return false;
		const auto b1 = static_cast<uint8_t>( p[i + 1u] );
		const auto b2 = static_cast<uint8_t>( p[i + 2u] );
		const auto b3 = static_cast<uint8_t>( p[i + 3u] );
		if ( ( b1 & 0xC0u ) != 0x80u || ( b2 & 0xC0u ) != 0x80u || ( b3 & 0xC0u ) != 0x80u )
			return false;
		if ( b0 == 0xF0u && b1 < 0x90u )
			return false; // overlong
		if ( b0 == 0xF4u && b1 > 0x8Fu )
			return false; // > U+10FFFF
		cp = ( static_cast<uint32_t>( b0 & 0x07u ) << 18u ) |
		     ( static_cast<uint32_t>( b1 & 0x3Fu ) << 12u ) |
		     ( static_cast<uint32_t>( b2 & 0x3Fu ) << 6u ) |
		     static_cast<uint32_t>( b3 & 0x3Fu );
		i += 4u;
		return true;
	}
	return false;
}

[[nodiscard]] constexpr bool utf8_valid( const char* p, size_t len ) noexcept
{
	size_t i = 0;
	uint32_t cp = 0;
	while ( i < len )
	{
		if ( !utf8_next_cp( p, len, i, cp ) )
			return false;
	}
	return true;
}

/// Returns the largest byte prefix `<= max_bytes` on a UTF-8 codepoint boundary,
/// or `0` if `p[0..len)` is not valid UTF-8.
[[nodiscard]] constexpr size_t utf8_truncate_len( const char* p, size_t len, size_t max_bytes ) noexcept
{
	size_t i = 0;
	size_t cut = 0;
	uint32_t cp = 0;
	while ( i < len )
	{
		if ( !utf8_next_cp( p, len, i, cp ) )
			return 0;
		if ( i <= max_bytes )
			cut = i;
	}
	return cut;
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
inline constexpr size_t kMaxMembers     = 64u;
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

[[nodiscard]] constexpr size_t leb128_max_chunks( size_t max_bytes ) noexcept
{
	return max_bytes + 1u;
}

[[nodiscard]] constexpr uint8_t leb128_rem_bits( size_t max_bytes ) noexcept
{
	return static_cast<uint8_t>( max_bytes );
}

/// Returns the encoded bit count of a Bounded LEB128 varint (`max_bytes` in `{2, 4, 8}`).
[[nodiscard]] constexpr size_t leb128_bits( uint64_t value, size_t max_bytes ) noexcept
{
	const size_t mc = leb128_max_chunks( max_bytes );
	for ( size_t c = 0; c + 1u < mc; ++c )
	{
		if ( value < 0x80u )
			return ( c + 1u ) * 8u;
		value >>= 7u;
	}
	return ( mc - 1u ) * 8u + leb128_rem_bits( max_bytes );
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
