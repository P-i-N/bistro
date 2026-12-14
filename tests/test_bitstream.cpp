#include <array>
#include <bit>
#include <limits>
#include <stddef.h>
#include <stdint.h>

#include <bistro/bitstream.hpp>

using namespace bistro;

namespace {

constexpr bool test_ceil_log2()
{
	return detail::ceil_log2( 1 ) == 0 && detail::ceil_log2( 2 ) == 1 && detail::ceil_log2( 3 ) == 2 &&
	       detail::ceil_log2( 4 ) == 2 && detail::ceil_log2( 5 ) == 3 && detail::ceil_log2( 15 ) == 4 &&
	       detail::ceil_log2( 16 ) == 4 && detail::ceil_log2( 17 ) == 5 && detail::ceil_log2( 256 ) == 8;
}

constexpr bool test_zigzag()
{
	constexpr int16_t i16_min = std::numeric_limits<int16_t>::min();
	constexpr int16_t i16_max = std::numeric_limits<int16_t>::max();
	constexpr int32_t i32_min = std::numeric_limits<int32_t>::min();
	constexpr int32_t i32_max = std::numeric_limits<int32_t>::max();
	constexpr int64_t i64_min = std::numeric_limits<int64_t>::min();
	constexpr int64_t i64_max = std::numeric_limits<int64_t>::max();

	if ( detail::zigzag_encode( int16_t{ 0 } ) != 0 || detail::zigzag_encode( int16_t{ -1 } ) != 1 ||
	     detail::zigzag_encode( int16_t{ 1 } ) != 2 || detail::zigzag_encode( int16_t{ -128 } ) != 255 ||
	     detail::zigzag_encode( int16_t{ 127 } ) != 254 )
		return false;

	for ( int16_t v : { int16_t{ 0 }, int16_t{ -1 }, int16_t{ 1 }, int16_t{ -128 }, int16_t{ 127 }, i16_min, i16_max } )
		if ( detail::zigzag_decode( detail::zigzag_encode( v ) ) != v )
			return false;
	for ( int32_t v : { int32_t{ 0 }, int32_t{ -1 }, int32_t{ 1 }, i32_min, i32_max } )
		if ( detail::zigzag_decode( detail::zigzag_encode( v ) ) != v )
			return false;
	for ( int64_t v : { int64_t{ 0 }, int64_t{ -1 }, int64_t{ 1 }, i64_min, i64_max } )
		if ( detail::zigzag_decode( detail::zigzag_encode( v ) ) != v )
			return false;
	return true;
}

constexpr bool test_lsb_bit_packing()
{
	std::array<uint8_t, 4> buf{};
	bit_writer w( buf );
	if ( !w.write_bits( 0b101, 3 ) )
		return false;
	if ( !w.write_bits( 0b11001, 5 ) )
		return false;
	if ( !w.write_bits( 0b1011, 4 ) )
		return false;
	const auto written = w.finish();
	if ( !written || *written != 2 )
		return false;
	if ( buf[0] != 0xCDu || buf[1] != 0x0Bu )
		return false;

	bit_reader r( std::span<const uint8_t>( buf ).first( *written ) );
	const auto a = r.read_bits( 3 );
	const auto b = r.read_bits( 5 );
	const auto c = r.read_bits( 4 );
	const auto read = r.finish();
	return a && *a == 0b101 && b && *b == 0b11001 && c && *c == 0b1011 && read && *read == 2;
}

constexpr bool test_64bit_unaligned()
{
	constexpr uint64_t pattern = 0xFEDCBA9876543210ULL;
	std::array<uint8_t, 16> buf{};
	bit_writer w( buf );
	if ( !w.write_bits( 0b101, 3 ) )
		return false;
	if ( !w.write_bits( pattern, 64 ) )
		return false;
	if ( !w.write_bits( 0x1FFFFFFFFFFFFFFULL, 57 ) )
		return false;
	const auto written = w.finish();
	if ( !written || *written != 16 )
		return false;

	bit_reader r( std::span<const uint8_t>( buf ).first( *written ) );
	const auto p0 = r.read_bits( 3 );
	const auto p1 = r.read_bits( 64 );
	const auto p2 = r.read_bits( 57 );
	const auto read = r.finish();
	return p0 && *p0 == 0b101 && p1 && *p1 == pattern && p2 && *p2 == 0x1FFFFFFFFFFFFFFULL && read && *read == 16;
}

constexpr bool test_bulk_bytes()
{
	constexpr std::array<uint8_t, 5> payload{ 0xDEu, 0xADu, 0xBEu, 0xEFu, 0x42u };

	// Byte-aligned bulk write & read (after 8 bits, plus buffered bytes in reader)
	{
		std::array<uint8_t, 8> buf{};
		bit_writer w( buf );
		if ( !w.write_bits( 0xA5u, 8 ) || !w.write_bytes( payload ) || !w.write_bits( 0b11u, 2 ) )
			return false;
		const auto written = w.finish();
		if ( !written || *written != 7 )
			return false;

		bit_reader r( std::span<const uint8_t>( buf ).first( *written ) );
		const auto h0 = r.read_bits( 3 );
		const auto h1 = r.read_bits( 5 ); // back to byte boundary
		std::array<uint8_t, 5> out{};
		if ( !h0 || !h1 || ( *h0 | ( *h1 << 3 ) ) != 0xA5u || !r.read_bytes( out ) )
			return false;
		const auto tail = r.read_bits( 2 );
		const auto fin = r.finish();
		if ( out != payload || !tail || *tail != 0b11u || !fin || *fin != 7 )
			return false;
	}

	// Unaligned bulk write & read (offset by 3 bits)
	{
		std::array<uint8_t, 8> buf{};
		bit_writer w( buf );
		if ( !w.write_bits( 0b101u, 3 ) || !w.write_bytes( payload ) || !w.write_bits( 0b0110u, 4 ) )
			return false;
		const auto written = w.finish();
		if ( !written || *written != 6 )
			return false;

		bit_reader r( std::span<const uint8_t>( buf ).first( *written ) );
		const auto pre = r.read_bits( 3 );
		std::array<uint8_t, 5> out{};
		if ( !pre || *pre != 0b101u || !r.read_bytes( out ) )
			return false;
		const auto post = r.read_bits( 4 );
		const auto fin = r.finish();
		if ( out != payload || !post || *post != 0b0110u || !fin || *fin != 6 )
			return false;
	}

	// Overflow when unaligned trailing bits cannot fit
	{
		std::array<uint8_t, 5> tight{};
		bit_writer w( tight );
		if ( !w.write_bits( 1u, 1 ) || w.write_bytes( payload ) )
			return false;
	}

	return true;
}

constexpr bool test_ubits_sbits()
{
	std::array<uint8_t, 32> buf{};
	bit_writer w( buf );
	if ( !w.write_ubits( 0, 1 ) || !w.write_ubits( 1, 1 ) || !w.write_ubits( 63, 6 ) )
		return false;
	if ( w.write_ubits( 64, 6 ).error() != error::OUT_OF_RANGE )
		return false;
	if ( !w.write_sbits( -2, 2 ) || !w.write_sbits( 1, 2 ) )
		return false;
	if ( w.write_sbits( 2, 2 ).error() != error::OUT_OF_RANGE )
		return false;
	if ( w.write_sbits( -3, 2 ).error() != error::OUT_OF_RANGE )
		return false;
	if ( !w.write_sbits( -512, 10 ) || !w.write_sbits( 511, 10 ) )
		return false;
	if ( !w.write_sbits( std::numeric_limits<int64_t>::min(), 64 ) )
		return false;
	if ( !w.write_ubits( std::numeric_limits<uint64_t>::max(), 64 ) )
		return false;
	if ( w.write_ubits( 0, 0 ).error() != error::OUT_OF_RANGE ||
	     w.write_ubits( 0, 65 ).error() != error::OUT_OF_RANGE ||
	     w.write_sbits( 0, 0 ).error() != error::OUT_OF_RANGE ||
	     w.write_sbits( 0, 1 ).error() != error::OUT_OF_RANGE ||
	     w.write_sbits( 0, 65 ).error() != error::OUT_OF_RANGE )
		return false;
	const auto written = w.finish();
	if ( !written )
		return false;

	bit_reader r_bad( std::span<const uint8_t>( buf ).first( *written ) );
	if ( r_bad.read_ubits( 0 ).error() != error::OUT_OF_RANGE ||
	     r_bad.read_ubits( 65 ).error() != error::OUT_OF_RANGE ||
	     r_bad.read_sbits( 0 ).error() != error::OUT_OF_RANGE ||
	     r_bad.read_sbits( 1 ).error() != error::OUT_OF_RANGE ||
	     r_bad.read_sbits( 65 ).error() != error::OUT_OF_RANGE )
		return false;

	bit_reader r( std::span<const uint8_t>( buf ).first( *written ) );
	const auto u0 = r.read_ubits( 1 );
	const auto u1 = r.read_ubits( 1 );
	const auto u6 = r.read_ubits( 6 );
	const auto s2a = r.read_sbits( 2 );
	const auto s2b = r.read_sbits( 2 );
	const auto s10a = r.read_sbits( 10 );
	const auto s10b = r.read_sbits( 10 );
	const auto s64 = r.read_sbits( 64 );
	const auto u64 = r.read_ubits( 64 );
	const auto read = r.finish();
	return u0 && *u0 == 0 && u1 && *u1 == 1 && u6 && *u6 == 63 && s2a && *s2a == -2 && s2b && *s2b == 1 && s10a &&
	       *s10a == -512 && s10b && *s10b == 511 && s64 && *s64 == std::numeric_limits<int64_t>::min() && u64 &&
	       *u64 == std::numeric_limits<uint64_t>::max() && read && *read == *written;
}

constexpr bool test_bounded_leb128()
{
	// Bit counts for Bounded LEB128
	if ( detail::leb128_bits( 0, 2 ) != 8 || detail::leb128_bits( 127, 2 ) != 8 ||
	     detail::leb128_bits( 128, 2 ) != 16 || detail::leb128_bits( 16383, 2 ) != 16 ||
	     detail::leb128_bits( 16384, 2 ) != 18 || detail::leb128_bits( 65535, 2 ) != 18 )
		return false;
	if ( detail::leb128_bits( 0, 4 ) != 8 || detail::leb128_bits( 0x7Fu, 4 ) != 8 ||
	     detail::leb128_bits( 0x80u, 4 ) != 16 || detail::leb128_bits( 0x3FFFu, 4 ) != 16 ||
	     detail::leb128_bits( 0x4000u, 4 ) != 24 || detail::leb128_bits( 0x1FFFFFu, 4 ) != 24 ||
	     detail::leb128_bits( 0x200000u, 4 ) != 32 || detail::leb128_bits( 0x0FFFFFFFu, 4 ) != 32 ||
	     detail::leb128_bits( 0x10000000u, 4 ) != 36 || detail::leb128_bits( 0xFFFFFFFFu, 4 ) != 36 )
		return false;
	if ( detail::leb128_bits( 0, 8 ) != 8 || detail::leb128_bits( 0x00FFFFFFFFFFFFFFULL, 8 ) != 64 ||
	     detail::leb128_bits( 0x0100000000000000ULL, 8 ) != 72 ||
	     detail::leb128_bits( std::numeric_limits<uint64_t>::max(), 8 ) != 72 )
		return false;

	// Round-trip boundary values across max_bytes in {2, 4, 8}
	constexpr uint64_t vals16[]{ 0, 1, 127, 128, 16383, 16384, 65535 };
	for ( uint64_t v : vals16 )
	{
		std::array<uint8_t, 4> buf{};
		bit_writer w( buf );
		if ( !w.write_varuint( v, 2 ) )
			return false;
		const auto written = w.finish();
		if ( !written )
			return false;
		bit_reader r( std::span<const uint8_t>( buf ).first( *written ) );
		const auto dec = r.read_varuint( 2 );
		const auto read = r.finish();
		if ( !dec || *dec != v || !read || *read != *written )
			return false;
	}

	constexpr uint64_t vals64[]{
		0, 1, 127, 128, 16383, 16384, 65535, 0x200000u, 0x10000000u, 0xFFFFFFFFu,
		0x00FFFFFFFFFFFFFFULL, 0x0100000000000000ULL, 0xFFFFFFFFFFFFFFFFULL
	};
	for ( uint64_t v : vals64 )
	{
		std::array<uint8_t, 12> buf{};
		bit_writer w( buf );
		if ( !w.write_varuint( v, 8 ) )
			return false;
		const auto written = w.finish();
		if ( !written )
			return false;
		bit_reader r( std::span<const uint8_t>( buf ).first( *written ) );
		const auto dec = r.read_varuint( 8 );
		const auto read = r.finish();
		if ( !dec || *dec != v || !read || *read != *written )
			return false;
	}

	// Overlong 2-byte LEB128 for value 0: [0x80, 0x00] -> INVALID_VARINT
	{
		const std::array<uint8_t, 2> overlong{ 0x80u, 0x00u };
		bit_reader r( overlong );
		const auto dec = r.read_varuint( 4 );
		if ( dec.has_value() || dec.error() != error::INVALID_VARINT )
			return false;
	}
	// Overlong 3-chunk 16-bit LEB128 with final 2 bits == 0: [0x80, 0x80, 0x00] -> INVALID_VARINT
	{
		const std::array<uint8_t, 3> overlong3{ 0x80u, 0x80u, 0x00u };
		bit_reader r( overlong3 );
		const auto dec = r.read_varuint( 2 );
		if ( dec.has_value() || dec.error() != error::INVALID_VARINT )
			return false;
	}

	return true;
}

constexpr bool test_reserved_and_align()
{
	std::array<uint8_t, 8> buf{};
	bit_writer w( buf );
	if ( w.bit_pos() != 0 )
		return false;
	if ( !w.write_ubits( 5, 3 ) || w.bit_pos() != 3 )
		return false;
	if ( !w.write_reserved( 2 ) || w.bit_pos() != 5 )
		return false;
	if ( !w.write_align( 8 ) || w.bit_pos() != 8 )
		return false;
	if ( !w.write_ubits( 0xABu, 8 ) || w.bit_pos() != 16 )
		return false;
	if ( !w.write_align( 16 ) || w.bit_pos() != 16 ) // already aligned
		return false;
	const auto written = w.finish();
	if ( !written || *written != 2 || buf[0] != 0x05u || buf[1] != 0xABu )
		return false;

	bit_reader r( std::span<const uint8_t>( buf ).first( *written ) );
	const auto v0 = r.read_ubits( 3 );
	if ( !v0 || *v0 != 5 || !r.read_reserved( 2 ) || !r.read_align( 8 ) || r.bit_pos() != 8 )
		return false;
	const auto v1 = r.read_ubits( 8 );
	if ( !v1 || *v1 != 0xABu || !r.read_align( 16 ) || !r.finish() )
		return false;

	// Non-zero reserved or alignment bits must return INVALID_PADDING
	const std::array<uint8_t, 2> bad_res{ 0x0Du, 0x00u }; // bit 3 set (inside reserved 2 at bits 3..4)
	{
		bit_reader rr( bad_res );
		if ( !rr.read_ubits( 3 ) )
			return false;
		const auto res = rr.read_reserved( 2 );
		if ( res.has_value() || res.error() != error::INVALID_PADDING )
			return false;
	}
	const std::array<uint8_t, 2> bad_aln{ 0x85u, 0x00u }; // bit 7 set (inside align 8 padding)
	{
		bit_reader ra( bad_aln );
		if ( !ra.read_ubits( 3 ) || !ra.read_reserved( 2 ) )
			return false;
		const auto res = ra.read_align( 8 );
		if ( res.has_value() || res.error() != error::INVALID_PADDING )
			return false;
	}
	return true;
}

constexpr bool test_padding_and_eof()
{
	// Non-zero end padding must fail with INVALID_PADDING
	const std::array<uint8_t, 1> bad_pad{ 0x85u }; // 3 bits read = 5, top bit set
	{
		bit_reader r( bad_pad );
		const auto v = r.read_bits( 3 );
		const auto fin = r.finish();
		if ( !v || *v != 5 || fin.has_value() || fin.error() != error::INVALID_PADDING )
			return false;
	}

	// Extra trailing bytes are allowed and untouched
	const std::array<uint8_t, 3> with_trail{ 0x05u, 0xFFu, 0xAAu };
	{
		bit_reader r( with_trail );
		const auto v = r.read_bits( 3 );
		const auto fin = r.finish();
		if ( !v || *v != 5 || !fin || *fin != 1 )
			return false;
	}

	// EOF when reading past end
	{
		bit_reader r{ bad_pad };
		const auto v = r.read_bits( 9 );
		if ( v.has_value() || v.error() != error::UNEXPECTED_EOF )
			return false;
	}

	// BufferTooSmall when writing past end
	{
		std::array<uint8_t, 1> small{};
		bit_writer w( small );
		if ( w.write_bits( 0x1FFu, 9 ) )
			return false;
		const auto fin = w.finish();
		if ( fin.has_value() || fin.error() != error::BUFFER_TOO_SMALL )
			return false;
	}

	return true;
}

constexpr bool test_float16()
{
	if ( float16{}.to_bits() != 0 || !float16{}.is_zero() )
		return false;
	if ( float16::from_float( -0.0f ).to_bits() != 0x8000u || !float16::from_float( -0.0f ).is_zero() )
		return false;
	if ( float16::from_float( 1.0f ).to_bits() != 0x3C00u || float16::from_bits( 0x3C00u ).to_float() != 1.0f )
		return false;
	if ( float16::from_float( -2.0f ).to_bits() != 0xC000u || float16::from_bits( 0xC000u ).to_float() != -2.0f )
		return false;
	if ( float16::from_float( 65504.0f ).to_bits() != 0x7BFFu || float16::from_bits( 0x7BFFu ).to_float() != 65504.0f )
		return false;
	if ( float16::from_float( 65520.0f ).to_bits() != 0x7C00u )
		return false;
	// Smallest positive subnormal: 2^-24
	constexpr float sub_min = 1.0f / 16777216.0f;
	if ( float16::from_float( sub_min ).to_bits() != 0x0001u || float16::from_bits( 0x0001u ).to_float() != sub_min )
		return false;
	// Numeric equality treats +0.0 == -0.0
	if ( !( float16::from_bits( 0x0000u ) == float16::from_bits( 0x8000u ) ) )
		return false;
	return true;
}

static_assert( test_ceil_log2() );
static_assert( test_zigzag() );
static_assert( test_lsb_bit_packing() );
static_assert( test_64bit_unaligned() );
static_assert( test_bulk_bytes() );
static_assert( test_ubits_sbits() );
static_assert( test_bounded_leb128() );
static_assert( test_reserved_and_align() );
static_assert( test_padding_and_eof() );
static_assert( test_float16() );

} // namespace

int main()
{
	return ( test_ceil_log2() && test_zigzag() && test_lsb_bit_packing() && test_64bit_unaligned() &&
	         test_bulk_bytes() && test_ubits_sbits() && test_bounded_leb128() && test_reserved_and_align() &&
	         test_padding_and_eof() && test_float16() )
	         ? 0
	         : 1;
}
