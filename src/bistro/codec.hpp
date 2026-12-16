#pragma once

#include <bit>
#include <cstring>
#include <expected>
#include <span>
#include <stddef.h>
#include <stdint.h>
#include <type_traits>

#include "./base.hpp"
#include "./bitstream.hpp"

namespace bistro {

/// Compile-time feature bitmask flags used to prune unused codec paths from the
/// shared ROM-table interpreter (`traits<T>::features`).
enum feature : uint32_t
{
	FEAT_NONE      = 0u,
	FEAT_MSG_MASK  = 1u << 0,
	FEAT_UNION     = 1u << 1,
	FEAT_NESTED    = 1u << 2,
	FEAT_OPTIONAL  = 1u << 3,
	FEAT_FIXED     = 1u << 4,
	FEAT_BOUNDED   = 1u << 5,
	FEAT_ENUM      = 1u << 6,
	FEAT_SBITS     = 1u << 7,
	FEAT_BITS64    = 1u << 8,
	FEAT_VARUINT   = 1u << 9,
	FEAT_VARSINT   = 1u << 10,
	FEAT_QNORM     = 1u << 11,
	FEAT_FIXED_PT  = 1u << 12,
	FEAT_F16       = 1u << 13,
	FEAT_F32       = 1u << 14,
	FEAT_F64       = 1u << 15,
	FEAT_FLAGS     = 1u << 16,
	FEAT_RANGE     = 1u << 17,
	FEAT_STRING    = 1u << 18,
	FEAT_ASCII     = 1u << 19,
	FEAT_SPARSE    = 1u << 20,
	FEAT_CLAMPED   = 1u << 21,
	FEAT_TRUNCATED = 1u << 22,
	FEAT_PAD_ALIGN  = 1u << 23,
	FEAT_ELEM_OPT   = 1u << 24,
	FEAT_CONST_BITS = 1u << 25,
	FEAT_ALL        = 0x03FFFFFFu,
};

namespace detail {

enum op_kind : uint8_t
{
	OP_UNIT       = 0,
	OP_BOOL       = 1,
	OP_UBITS      = 2,
	OP_SBITS      = 3,
	OP_VARUINT    = 4,
	OP_VARSINT    = 5,
	OP_QNORM      = 6,
	OP_FIXED      = 7,
	OP_F16        = 8,
	OP_F32        = 9,
	OP_F64        = 10,
	OP_ENUM       = 11,
	OP_NESTED     = 12,
	OP_ENUM_S     = 13,
	OP_ENUM_VU    = 14,
	OP_ENUM_VS    = 15,
	OP_FLAGS      = 16,
	OP_RANGE_U    = 17,
	OP_RANGE_S    = 18,
	OP_STRING     = 19,
	OP_ASCII      = 20,
	OP_RESERVED   = 21,
	OP_ALIGN      = 22,
	OP_CONST_BITS = 23,
};

inline constexpr uint8_t FL_MASKABLE  = 0x01u;
inline constexpr uint8_t FL_OPTIONAL  = 0x02u;
inline constexpr uint8_t FL_SPARSE    = 0x04u;
inline constexpr uint8_t FL_CLAMPED   = 0x08u;
inline constexpr uint8_t FL_TRUNCATED = 0x10u;
inline constexpr uint8_t FL_FIXED     = 0x20u;
inline constexpr uint8_t FL_BOUNDED   = 0x40u;
inline constexpr uint8_t FL_ELEM_OPT  = 0x80u;

enum type_kind : uint8_t
{
	TK_STRUCT      = 0u,
	TK_MESSAGE     = 1u,
	TK_UNION       = 2u,
	TK_MASK        = 0x03u,
	TF_CAN_BE_ZERO = 0x04u,
	TF_HAS_ALIGN   = 0x80u,
};

inline constexpr uint8_t QF_SYMMETRIC   = 0x01u;
inline constexpr uint8_t QF_EXACT_ZERO  = 0x02u;
inline constexpr uint8_t QF_CAN_BE_ZERO = 0x04u;

using enum_valid_fn = bool ( * )( uint64_t ) noexcept;

template <typename E>
[[nodiscard]] bool enum_valid_wrap( uint64_t raw ) noexcept
{
	using U = std::underlying_type_t<E>;
	if constexpr ( std::is_signed_v<U> )
	{
		const auto s = static_cast<int64_t>( raw );
		const auto narrowed = static_cast<U>( s );
		if ( static_cast<int64_t>( narrowed ) != s )
			return false;
		return enum_traits<E>::is_valid( narrowed );
	}
	else
	{
		const auto narrowed = static_cast<U>( raw );
		if ( static_cast<uint64_t>( narrowed ) != raw )
			return false;
		return enum_traits<E>::is_valid( narrowed );
	}
}

struct type_desc;

struct range_desc
{
	int64_t min_val;
	int64_t max_val;
	uint64_t span;
};

struct quant_desc
{
	double min_d;
	double span_or_step_d;
	float min_f;
	float max_f;
	uint32_t max_q;
	uint32_t q_zero;
	uint8_t qflags;
};

union sub_ref
{
	const type_desc* td;
	enum_valid_fn fn;
	const uint64_t* mask_ptr;
	const range_desc* range;
	const quant_desc* quant;
};

/// 8-byte ROM descriptor for one struct/message member or union variant.
struct field_desc
{
	uint8_t op;       // op_kind
	uint8_t flags;    // FL_*
	uint8_t param;    // bit width W (1..64), varint max_bytes (2,4,8), align A (2..64), or OP_CONST_BITS width (1..24)
	uint8_t sub_idx;  // index into type_desc::subs (or OP_CONST_BITS bits 0..7)
	uint8_t bound;    // N for fixed / Max for bounded (1..254) (or OP_CONST_BITS bits 8..15)
	uint8_t esz_hint; // scalar element byte size (0,1,2,4,8) (or OP_CONST_BITS bits 16..23)
	uint16_t offset;  // byte offset (0..65535; 0 for layout directives)

	[[nodiscard]] constexpr uint32_t const_bits24() const noexcept
	{
		return static_cast<uint32_t>( sub_idx ) | ( static_cast<uint32_t>( bound ) << 8u ) |
		       ( static_cast<uint32_t>( esz_hint ) << 16u );
	}
};

static_assert( sizeof( field_desc ) == 8, "bistro: field_desc must pack into 8 bytes" );

/// Compact ROM descriptor for a `struct`, `message`, or `union`.
struct type_desc
{
	uint8_t kind;         // bits 0..1: TK_*; bit 2: TF_CAN_BE_ZERO; bits 3..5: log2(alignof(T)); bit 7: TF_HAS_ALIGN
	uint8_t meta_bits;    // mask_bits (0..32) or tag_bits (0..8)
	uint8_t count;        // member count (0..64) or variant count (1..255)
	uint8_t max_bytes;    // max wire bytes (0..254)
	uint16_t elem_sz;     // sizeof(T) (0..65535)
	uint16_t tag_or_zero; // union: Tag byte offset; struct/message: exact zero_bits (0..2032)
	const field_desc* fields;
	const sub_ref* subs;

	[[nodiscard]] constexpr uint8_t type_kind() const noexcept { return static_cast<uint8_t>( kind & TK_MASK ); }
	[[nodiscard]] constexpr bool has_align() const noexcept { return ( kind & TF_HAS_ALIGN ) != 0u; }
	[[nodiscard]] constexpr uint16_t sizeof_t() const noexcept { return elem_sz; }
	[[nodiscard]] constexpr bool can_be_zero() const noexcept { return ( kind & TF_CAN_BE_ZERO ) != 0u; }
	[[nodiscard]] constexpr size_t align_t() const noexcept { return size_t{ 1 } << ( ( kind >> 3u ) & 0x07u ); }
};

[[nodiscard]] constexpr uint8_t pack_type_kind( uint8_t tk, bool has_align, bool can_be_zero, size_t align_t ) noexcept
{
	const auto log2_a = static_cast<unsigned>( std::bit_width( align_t ) - 1 );
	return static_cast<uint8_t>(
	  tk |
	  ( can_be_zero ? static_cast<unsigned>( TF_CAN_BE_ZERO ) : 0u ) |
	  ( ( log2_a & 0x07u ) << 3u ) |
	  ( has_align ? static_cast<unsigned>( TF_HAS_ALIGN ) : 0u ) );
}

////////////////////////////////////////////////////////////////////////////////

[[nodiscard]] inline uint64_t load_le( const uint8_t* p, size_t sz ) noexcept
{
	uint64_t v = 0;
#if !defined( __OPTIMIZE_SIZE__ )
	if constexpr ( std::endian::native == std::endian::little )
	{
		std::memcpy( &v, p, sz );
		return v;
	}
#endif
	for ( size_t i = 0; i < sz; ++i )
		v |= static_cast<uint64_t>( p[i] ) << ( 8u * i );
	return v;
}

[[nodiscard]] inline int64_t load_le_s( const uint8_t* p, size_t sz ) noexcept
{
	uint64_t v = load_le( p, sz );
	if ( sz < 8 )
	{
		const auto bits = static_cast<uint8_t>( sz * 8u );
		if ( ( v & ( uint64_t{ 1 } << ( bits - 1u ) ) ) != 0 )
			v |= ~( ( uint64_t{ 1 } << bits ) - 1u );
	}
	return static_cast<int64_t>( v );
}

inline void store_le( uint8_t* p, size_t sz, uint64_t v ) noexcept
{
#if !defined( __OPTIMIZE_SIZE__ )
	if constexpr ( std::endian::native == std::endian::little )
	{
		std::memcpy( p, &v, sz );
		return;
	}
#endif
	for ( size_t i = 0; i < sz; ++i )
		p[i] = static_cast<uint8_t>( v >> ( 8u * i ) );
}

[[nodiscard]] inline uint8_t ceil_log2_u32( uint32_t n ) noexcept
{
	return n <= 1u ? 0u : static_cast<uint8_t>( std::bit_width( n - 1u ) );
}

[[nodiscard]] inline size_t elem_size( const type_desc& td, const field_desc& fd ) noexcept
{
	return ( fd.op == OP_NESTED ) ? td.subs[fd.sub_idx].td->sizeof_t() : fd.esz_hint;
}

[[nodiscard]] inline size_t elem_align( const type_desc& td, const field_desc& fd ) noexcept
{
	if ( fd.op == OP_NESTED )
		return td.subs[fd.sub_idx].td->align_t();
	if ( fd.op == OP_F64 )
		return alignof( double );
	switch ( fd.esz_hint )
	{
		case 2: return alignof( uint16_t );
		case 4: return alignof( uint32_t );
		case 8: return alignof( uint64_t );
		default: return 1;
	}
}

[[nodiscard]] inline size_t optional_flag_offset( const type_desc& td, const field_desc& fd ) noexcept
{
	const size_t esz = elem_size( td, fd );
	const size_t ealign = elem_align( td, fd );
	const size_t stride =
	  ( ( fd.flags & FL_ELEM_OPT ) != 0u ) ? ( ( esz + 1u + ealign - 1u ) & ~( ealign - 1u ) ) : esz;
	if ( ( fd.flags & FL_FIXED ) != 0 )
		return stride * fd.bound;
	if ( ( fd.flags & FL_BOUNDED ) != 0 )
		return ( stride * fd.bound + 1u + ealign - 1u ) & ~( ealign - 1u );
	return esz;
}

[[nodiscard]] inline uint32_t clamp_quant_raw( double raw_q, uint32_t max_q ) noexcept
{
	const auto hi = static_cast<uint32_t>( std::bit_cast<uint64_t>( raw_q ) >> 32u );
	if ( ( hi & 0x80000000u ) != 0u )
		return 0u;
	if ( hi >= 0x41700000u ) // >= 2^24 (16777216.0), whereas max_q <= 2^24 - 1
		return max_q;
	const auto q = static_cast<uint32_t>( raw_q );
	return ( q > max_q ) ? max_q : q;
}

[[nodiscard]] inline bool quantize_qnorm( const quant_desc& qd, float x, bool clamped, uint32_t& out_q ) noexcept
{
	if ( is_f32_nan( x ) )
		return false;
	if ( x < qd.min_f || x > qd.max_f )
	{
		if ( !clamped )
			return false;
		x = ( x < qd.min_f ) ? qd.min_f : qd.max_f;
	}
	if ( ( qd.qflags & QF_SYMMETRIC ) != 0u )
	{
		if ( x == 0.0f )
		{
			out_q = 0u;
			return true;
		}
		const double ax = ( x < 0.0f ) ? -static_cast<double>( x ) : static_cast<double>( x );
		const double raw_qa = ( ax / qd.span_or_step_d ) * static_cast<double>( qd.max_q ) + 0.5;
		const uint32_t qa = clamp_quant_raw( raw_qa, qd.max_q );
		const int32_t qs = ( x < 0.0f ) ? -static_cast<int32_t>( qa ) : static_cast<int32_t>( qa );
		out_q = static_cast<uint32_t>( qs );
		return true;
	}
	const double raw_q = ( ( static_cast<double>( x ) - qd.min_d ) / qd.span_or_step_d ) * static_cast<double>( qd.max_q ) + 0.5;
	out_q = clamp_quant_raw( raw_q, qd.max_q );
	return true;
}

[[nodiscard]] inline bool dequantize_qnorm( const quant_desc& qd, uint8_t width, uint32_t raw, float& out_x ) noexcept
{
	if ( ( qd.qflags & QF_SYMMETRIC ) != 0u )
	{
		if ( ( raw & ( uint32_t{ 1 } << ( width - 1u ) ) ) != 0u )
			raw |= ~( ( uint32_t{ 1 } << width ) - 1u );
		const auto q = static_cast<int32_t>( raw );
		if ( q == -( int32_t{ 1 } << ( width - 1u ) ) )
			return false;
		if ( q == 0 )
		{
			out_x = 0.0f;
			return true;
		}
		if ( q == static_cast<int32_t>( qd.max_q ) )
		{
			out_x = qd.max_f;
			return true;
		}
		if ( q == -static_cast<int32_t>( qd.max_q ) )
		{
			out_x = qd.min_f;
			return true;
		}
		out_x = static_cast<float>( ( static_cast<double>( q ) / static_cast<double>( qd.max_q ) ) * qd.span_or_step_d );
		return true;
	}
	if ( raw == 0u )
	{
		out_x = qd.min_f;
		return true;
	}
	if ( raw == qd.max_q )
	{
		out_x = qd.max_f;
		return true;
	}
	if ( ( qd.qflags & QF_EXACT_ZERO ) != 0u && raw == qd.q_zero )
	{
		out_x = 0.0f;
		return true;
	}
	out_x = static_cast<float>( qd.min_d + ( static_cast<double>( raw ) / static_cast<double>( qd.max_q ) ) * qd.span_or_step_d );
	return true;
}

[[nodiscard]] inline bool quantize_fixed( const quant_desc& qd, float x, bool clamped, uint32_t& out_q ) noexcept
{
	if ( is_f32_nan( x ) )
		return false;
	if ( x < qd.min_f || x > qd.max_f )
	{
		if ( !clamped )
			return false;
		x = ( x < qd.min_f ) ? qd.min_f : qd.max_f;
	}
	const double raw_q = ( static_cast<double>( x ) - qd.min_d ) / qd.span_or_step_d + 0.5;
	out_q = clamp_quant_raw( raw_q, qd.max_q );
	return true;
}

[[nodiscard]] inline bool dequantize_fixed( const quant_desc& qd, uint32_t raw, float& out_x ) noexcept
{
	if ( raw > qd.max_q )
		return false;
	if ( raw == 0u )
	{
		out_x = qd.min_f;
		return true;
	}
	if ( raw == qd.max_q )
	{
		out_x = qd.max_f;
		return true;
	}
	if ( ( qd.qflags & QF_EXACT_ZERO ) != 0u && raw == qd.q_zero )
	{
		out_x = 0.0f;
		return true;
	}
	out_x = static_cast<float>( qd.min_d + static_cast<double>( raw ) * qd.span_or_step_d );
	return true;
}

[[nodiscard]] inline bool count_utf8_codepoints( const char* p, size_t byte_len, size_t& out_cps ) noexcept
{
	size_t i = 0;
	size_t cps = 0;
	uint32_t cp = 0;
	while ( i < byte_len )
	{
		if ( !utf8_next_cp( p, byte_len, i, cp ) )
			return false;
		++cps;
	}
	out_cps = cps;
	return true;
}

////////////////////////////////////////////////////////////////////////////////

/// Compact sticky-overflow LSB-first bit writer (`cap <= 255` since valid packets are `<= 254` bytes).
/// Eliminates per-field `BUFFER_TOO_SMALL` branches and requires zero stack scratch buffer.
struct fast_writer
{
	uint8_t* out;
	uint32_t acc = 0;
	uint8_t cap;
	uint8_t pos = 0;
	uint8_t acc_bits = 0;
	bool overflow = false;

	constexpr fast_writer( uint8_t* o, uint8_t c ) noexcept : out( o ), cap( c ) {}

	[[nodiscard]] constexpr size_t bit_pos() const noexcept
	{
		return static_cast<size_t>( pos ) * 8u + acc_bits;
	}

	void write_bits24( uint32_t value, uint8_t count ) noexcept
	{
		const uint32_t mask = ( uint32_t{ 1 } << count ) - 1u;
		acc |= ( value & mask ) << acc_bits;
		acc_bits = static_cast<uint8_t>( acc_bits + count );
		while ( acc_bits >= 8u )
		{
			if ( pos < cap )
				out[pos++] = static_cast<uint8_t>( acc & 0xFFu );
			else
				overflow = true;
			acc >>= 8u;
			acc_bits = static_cast<uint8_t>( acc_bits - 8u );
		}
	}

	BISTRO_SIZE_NOINLINE void write_bits32( uint32_t value, uint8_t count ) noexcept
	{
		if ( count == 0u )
			return;
		if ( count > 24u )
		{
			write_bits24( value & 0xFFFFFFu, 24u );
			write_bits24( value >> 24u, static_cast<uint8_t>( count - 24u ) );
			return;
		}
		write_bits24( value, count );
	}

	void write_bits64( uint64_t value, uint8_t count ) noexcept
	{
		if ( count <= 32u )
		{
			write_bits32( static_cast<uint32_t>( value ), count );
			return;
		}
		write_bits32( static_cast<uint32_t>( value ), 32u );
		write_bits32( static_cast<uint32_t>( value >> 32u ), static_cast<uint8_t>( count - 32u ) );
	}

	void write_bytes( const uint8_t* data, size_t n ) noexcept
	{
		if ( n == 0u )
			return;
		if ( overflow || static_cast<size_t>( cap - pos ) < n )
		{
			overflow = true;
			return;
		}
		if ( acc_bits == 0u )
		{
			std::memcpy( out + pos, data, n );
			pos = static_cast<uint8_t>( pos + n );
			return;
		}
		for ( size_t i = 0; i < n; ++i )
		{
			acc |= static_cast<uint32_t>( data[i] ) << acc_bits;
			out[pos++] = static_cast<uint8_t>( acc & 0xFFu );
			acc >>= 8u;
		}
	}

	[[nodiscard]] std::expected<size_t, error> finish() noexcept
	{
		if ( acc_bits > 0u )
		{
			if ( pos < cap )
				out[pos++] = static_cast<uint8_t>( acc & 0xFFu );
			else
				overflow = true;
		}
		if ( overflow )
			return std::unexpected( error::BUFFER_TOO_SMALL );
		return static_cast<size_t>( pos );
	}
};

/// Compact sticky-EOF LSB-first bit reader eliminating per-field `std::expected` unpacking.
struct fast_reader
{
	const uint8_t* in;
	uint32_t acc = 0;
	uint16_t cap;
	uint16_t pos = 0;
	uint8_t acc_bits = 0;
	bool eof = false;

	constexpr fast_reader( const uint8_t* p, uint16_t c ) noexcept : in( p ), cap( c ) {}

	[[nodiscard]] constexpr size_t bit_pos() const noexcept
	{
		return static_cast<size_t>( pos ) * 8u - acc_bits;
	}

	[[nodiscard]] uint32_t read_bits24( uint8_t count ) noexcept
	{
		while ( acc_bits < count && pos < cap )
		{
			acc |= static_cast<uint32_t>( in[pos++] ) << acc_bits;
			acc_bits = static_cast<uint8_t>( acc_bits + 8u );
		}
		if ( acc_bits < count )
		{
			eof = true;
			acc = 0;
			acc_bits = 0;
			return 0u;
		}
		const uint32_t out = acc & ( ( uint32_t{ 1 } << count ) - 1u );
		acc >>= count;
		acc_bits = static_cast<uint8_t>( acc_bits - count );
		return out;
	}

	BISTRO_SIZE_NOINLINE [[nodiscard]] uint32_t read_bits32( uint8_t count ) noexcept
	{
		if ( count == 0u )
			return 0u;
		if ( count <= 24u )
			return read_bits24( count );
		const uint32_t lo = read_bits24( 24u );
		const uint32_t hi = read_bits24( static_cast<uint8_t>( count - 24u ) );
		return lo | ( hi << 24u );
	}

	[[nodiscard]] uint64_t read_bits64( uint8_t count ) noexcept
	{
		if ( count <= 32u )
			return read_bits32( count );
		const uint32_t lo = read_bits32( 32u );
		const uint32_t hi = read_bits32( static_cast<uint8_t>( count - 32u ) );
		return static_cast<uint64_t>( lo ) | ( static_cast<uint64_t>( hi ) << 32u );
	}

	void read_bytes( uint8_t* dest, size_t n ) noexcept
	{
		if ( n == 0u )
			return;
		const size_t avail = static_cast<size_t>( cap - pos ) + ( acc_bits >> 3u );
		if ( eof || avail < n )
		{
			eof = true;
			return;
		}
		if ( ( acc_bits & 7u ) == 0u )
		{
			size_t i = 0;
			while ( acc_bits > 0u && i < n )
			{
				dest[i++] = static_cast<uint8_t>( acc & 0xFFu );
				acc >>= 8u;
				acc_bits = static_cast<uint8_t>( acc_bits - 8u );
			}
			const size_t tail = n - i;
			if ( tail > 0u )
			{
				std::memcpy( dest + i, in + pos, tail );
				pos = static_cast<uint16_t>( pos + tail );
			}
			return;
		}
		for ( size_t i = 0; i < n; ++i )
		{
			if ( acc_bits < 8u )
			{
				acc |= static_cast<uint32_t>( in[pos++] ) << acc_bits;
				acc_bits = static_cast<uint8_t>( acc_bits + 8u );
			}
			dest[i] = static_cast<uint8_t>( acc & 0xFFu );
			acc >>= 8u;
			acc_bits = static_cast<uint8_t>( acc_bits - 8u );
		}
	}

	[[nodiscard]] std::expected<size_t, error> finish() const noexcept
	{
		const auto rem = static_cast<uint8_t>( acc_bits & 7u );
		if ( rem != 0u && ( acc & ( ( uint32_t{ 1 } << rem ) - 1u ) ) != 0u )
			return std::unexpected( error::INVALID_PADDING );
		return static_cast<size_t>( pos - ( ( acc_bits - rem ) >> 3u ) );
	}
};

////////////////////////////////////////////////////////////////////////////////

inline constexpr uint8_t kOkSentinel = 0xFFu;
[[nodiscard]] constexpr error ok_sentinel() noexcept { return static_cast<error>( kOkSentinel ); }
[[nodiscard]] constexpr bool is_ok( error e ) noexcept { return static_cast<uint8_t>( e ) == kOkSentinel; }

template <uint32_t F>
struct engine
{
	static constexpr bool Has64 = ( F & FEAT_BITS64 ) != 0;
	static constexpr bool HasArray = ( F & ( FEAT_FIXED | FEAT_BOUNDED ) ) != 0;

	[[nodiscard]] static size_t elem_sz( const type_desc& td, const field_desc& fd ) noexcept
	{
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( fd.op == OP_NESTED )
				return td.subs[fd.sub_idx].td->sizeof_t();
		static_cast<void>( td );
		return fd.esz_hint;
	}

	[[nodiscard]] static size_t elem_stride( const type_desc& td, const field_desc& fd, size_t esz ) noexcept
	{
		if constexpr ( ( F & FEAT_ELEM_OPT ) != 0 )
			if ( ( fd.flags & FL_ELEM_OPT ) != 0u )
			{
				const size_t ealign = elem_align( td, fd );
				return ( esz + 1u + ealign - 1u ) & ~( ealign - 1u );
			}
		static_cast<void>( td );
		static_cast<void>( fd );
		return esz;
	}

	static void write_u( fast_writer& w, uint64_t v, uint8_t count ) noexcept
	{
		if constexpr ( !Has64 )
			w.write_bits32( static_cast<uint32_t>( v ), count );
		else
			w.write_bits64( v, count );
	}

	[[nodiscard]] static uint64_t read_u( fast_reader& r, uint8_t count ) noexcept
	{
		if constexpr ( !Has64 )
			return r.read_bits32( count );
		else
			return r.read_bits64( count );
	}

	[[nodiscard]] static bool is_zero_base( const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p ) noexcept
	{
		const bool clamped = ( ( F & FEAT_CLAMPED ) != 0 ) && ( ( fd.flags & FL_CLAMPED ) != 0u );
		switch ( fd.op )
		{
			case OP_RESERVED:
			case OP_ALIGN:
			case OP_UNIT:
				return true;
			case OP_NESTED:
				if constexpr ( ( F & FEAT_NESTED ) != 0 )
					return is_zero_type( *td.subs[fd.sub_idx].td, p );
				break;
			case OP_QNORM:
				if constexpr ( ( F & FEAT_QNORM ) != 0 )
				{
					const quant_desc& qd = *td.subs[fd.sub_idx].quant;
					if ( ( qd.qflags & QF_CAN_BE_ZERO ) == 0u )
						return false;
					const float x = std::bit_cast<float>( static_cast<uint32_t>( load_le( p, 4 ) ) );
					uint32_t q = 0;
					return quantize_qnorm( qd, x, clamped, q ) && q == qd.q_zero;
				}
				break;
			case OP_FIXED:
				if constexpr ( ( F & FEAT_FIXED_PT ) != 0 )
				{
					const quant_desc& qd = *td.subs[fd.sub_idx].quant;
					if ( ( qd.qflags & QF_CAN_BE_ZERO ) == 0u )
						return false;
					const float x = std::bit_cast<float>( static_cast<uint32_t>( load_le( p, 4 ) ) );
					uint32_t q = 0;
					return quantize_fixed( qd, x, clamped, q ) && q == qd.q_zero;
				}
				break;
			case OP_RANGE_U:
				if constexpr ( ( F & FEAT_RANGE ) != 0 )
				{
					const range_desc& rd = *td.subs[fd.sub_idx].range;
					const auto umin = static_cast<uint64_t>( rd.min_val );
					if ( umin != 0u )
						return false;
					return load_le( p, esz ) == 0u;
				}
				break;
			case OP_RANGE_S:
				if constexpr ( ( F & FEAT_RANGE ) != 0 )
				{
					const range_desc& rd = *td.subs[fd.sub_idx].range;
					if ( rd.min_val > 0 || rd.max_val < 0 )
						return false;
					int64_t v = load_le_s( p, esz );
					if ( clamped )
					{
						if ( v < rd.min_val )
							v = rd.min_val;
						else if ( v > rd.max_val )
							v = rd.max_val;
					}
					return v == 0;
				}
				break;
			case OP_ASCII:
				if constexpr ( ( F & FEAT_ASCII ) != 0 )
					return false;
				break;
			case OP_F16:
				if constexpr ( ( F & FEAT_F16 ) != 0 )
					return ( load_le( p, 2 ) & 0x7FFFu ) == 0;
				break;
			case OP_F32:
				if constexpr ( ( F & FEAT_F32 ) != 0 )
					return ( load_le( p, 4 ) & 0x7FFFFFFFu ) == 0;
				break;
			case OP_F64:
				if constexpr ( ( F & FEAT_F64 ) != 0 )
					return ( load_le( p, 8 ) & 0x7FFFFFFFFFFFFFFFULL ) == 0;
				break;
			default:
				break;
		}
		return load_le( p, esz ) == 0;
	}

	[[nodiscard]] static bool is_zero_field( const type_desc& td, const field_desc& fd, const uint8_t* p ) noexcept
	{
		if constexpr ( ( F & FEAT_PAD_ALIGN ) != 0 )
			if ( fd.op == OP_RESERVED || fd.op == OP_ALIGN )
				return true;
		if constexpr ( ( F & FEAT_CONST_BITS ) != 0 )
			if ( fd.op == OP_CONST_BITS )
				return fd.const_bits24() == 0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( fd.flags & FL_OPTIONAL ) != 0u )
				return p[optional_flag_offset( td, fd )] == 0;
		const size_t esz = elem_sz( td, fd );
		const size_t stride = elem_stride( td, fd, esz );
		if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
			if ( ( fd.flags & FL_BOUNDED ) != 0u )
				return p[stride * fd.bound] == 0;
		if constexpr ( ( F & FEAT_FIXED ) != 0 )
			if ( ( fd.flags & FL_FIXED ) != 0u )
			{
				if constexpr ( ( F & FEAT_ELEM_OPT ) != 0 )
					if ( ( fd.flags & FL_ELEM_OPT ) != 0u )
					{
						for ( uint8_t i = 0; i < fd.bound; ++i )
							if ( ( p + i * stride )[esz] != 0u )
								return false;
						return true;
					}
				for ( uint8_t i = 0; i < fd.bound; ++i )
					if ( !is_zero_base( td, fd, esz, p + i * esz ) )
						return false;
				return true;
			}
		return is_zero_base( td, fd, esz, p );
	}

	BISTRO_SIZE_NOINLINE [[nodiscard]] static bool is_zero_type( const type_desc& td, const uint8_t* obj ) noexcept
	{
		if ( !td.can_be_zero() )
			return false;
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.type_kind() == TK_UNION )
				return false;
		for ( uint8_t i = 0; i < td.count; ++i )
			if ( !is_zero_field( td, td.fields[i], obj + td.fields[i].offset ) )
				return false;
		return true;
	}

	/// `O(1)` Mode `0` zero-representation bit size of a maskable field `fd`.
	[[nodiscard]] static size_t field_zero_bits( const type_desc& td, const field_desc& fd ) noexcept
	{
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( fd.flags & FL_OPTIONAL ) != 0u )
				return 1u;
		if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
			if ( ( fd.flags & FL_BOUNDED ) != 0u )
				return ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
		size_t base_z = fd.param;
		if constexpr ( ( F & FEAT_ELEM_OPT ) != 0 )
			if ( ( fd.flags & FL_ELEM_OPT ) != 0u )
				base_z = 1u;
		if constexpr ( ( F & FEAT_SPARSE ) != 0 )
			if ( ( fd.flags & FL_SPARSE ) != 0u )
				base_z = 1u;
		if ( base_z != 1u )
		{
			if constexpr ( ( F & FEAT_NESTED ) != 0 )
				if ( fd.op == OP_NESTED )
					base_z = td.subs[fd.sub_idx].td->tag_or_zero;
			if constexpr ( ( F & ( FEAT_VARUINT | FEAT_VARSINT ) ) != 0 )
				if ( fd.op == OP_VARUINT || fd.op == OP_VARSINT || fd.op == OP_ENUM_VU || fd.op == OP_ENUM_VS )
					base_z = 8u;
		}
		if constexpr ( ( F & FEAT_FIXED ) != 0 )
			if ( ( fd.flags & FL_FIXED ) != 0u )
				return base_z * fd.bound;
		return base_z;
	}

	/// Fast `O(count)` Mode `0` vs Mode `1` selection when no `align` is present.
	static void select_msg_mode_fast( const type_desc& td, const uint8_t* obj, bool& use_masked, uint32_t& mask ) noexcept
	{
		mask = 0;
		size_t saved = 0;
		uint8_t midx = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
		{
			const field_desc& fd = td.fields[i];
			if ( ( fd.flags & FL_MASKABLE ) == 0u )
				continue;
			if ( is_zero_field( td, fd, obj + fd.offset ) )
			{
				saved += field_zero_bits( td, fd );
			}
			else
			{
				mask |= uint32_t{ 1 } << midx;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( ( fd.flags & FL_BOUNDED ) != 0u && std::has_single_bit( fd.bound ) )
						++saved;
			}
			++midx;
		}
		use_masked = ( td.meta_bits == 1u ) ? ( mask == 0u ) : ( saved > td.meta_bits );
	}

	static void measure_base_at( const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p, size_t& bit_pos ) noexcept
	{
		if ( fd.op == OP_UNIT )
			return;
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( fd.op == OP_NESTED )
			{
				measure_type_at( *td.subs[fd.sub_idx].td, p, bit_pos );
				return;
			}
		if constexpr ( ( F & FEAT_VARUINT ) != 0 )
			if ( fd.op == OP_VARUINT || ( ( F & FEAT_ENUM ) != 0 && fd.op == OP_ENUM_VU ) )
			{
				bit_pos += leb128_bits( load_le( p, esz ), fd.param );
				return;
			}
		if constexpr ( ( F & FEAT_VARSINT ) != 0 )
			if ( fd.op == OP_VARSINT || ( ( F & FEAT_ENUM ) != 0 && fd.op == OP_ENUM_VS ) )
			{
				bit_pos += leb128_bits( zigzag_enc_raw( load_le_s( p, esz ), esz ), fd.param );
				return;
			}
		bit_pos += fd.param;
	}

	static void measure_elem_at( const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p, size_t& bit_pos ) noexcept
	{
		if constexpr ( ( F & FEAT_ELEM_OPT ) != 0 )
			if ( ( fd.flags & FL_ELEM_OPT ) != 0u )
			{
				bit_pos += 1u;
				if ( p[esz] == 0u )
					return;
			}
		if constexpr ( ( F & FEAT_SPARSE ) != 0 )
			if ( ( fd.flags & FL_SPARSE ) != 0u )
			{
				bit_pos += 1u;
				if ( !is_zero_base( td, fd, esz, p ) )
					measure_base_at( td, fd, esz, p, bit_pos );
				return;
			}
		measure_base_at( td, fd, esz, p, bit_pos );
	}

	static void measure_field_at( const type_desc& td, const field_desc& fd, const uint8_t* p, bool masked, size_t& bit_pos ) noexcept
	{
		if constexpr ( ( F & FEAT_PAD_ALIGN ) != 0 )
		{
			if ( fd.op == OP_RESERVED )
			{
				bit_pos += fd.param;
				return;
			}
			if ( fd.op == OP_ALIGN )
			{
				const size_t mask = static_cast<size_t>( fd.param ) - 1u;
				bit_pos += ( fd.param - ( bit_pos & mask ) ) & mask;
				return;
			}
		}
		if constexpr ( ( F & FEAT_CONST_BITS ) != 0 )
			if ( fd.op == OP_CONST_BITS )
			{
				bit_pos += fd.param;
				return;
			}
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( fd.flags & FL_OPTIONAL ) != 0u )
			{
				bit_pos += 1u;
				if ( p[optional_flag_offset( td, fd )] != 0 )
				{
					field_desc inner = fd;
					inner.flags = static_cast<uint8_t>( inner.flags & ~FL_OPTIONAL );
					measure_field_at( td, inner, p, false, bit_pos );
				}
				return;
			}
		const size_t esz = elem_sz( td, fd );
		const size_t stride = elem_stride( td, fd, esz );
		if constexpr ( HasArray )
			if ( ( fd.flags & ( FL_FIXED | FL_BOUNDED ) ) != 0u )
			{
				const bool bounded = ( fd.flags & FL_BOUNDED ) != 0u;
				size_t n = bounded ? p[stride * fd.bound] : fd.bound;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( bounded )
					{
						if ( n > fd.bound )
							n = fd.bound;
						if constexpr ( ( F & FEAT_ASCII ) != 0 )
							if ( fd.op == OP_ASCII )
							{
								size_t cps = 0;
								if ( count_utf8_codepoints( reinterpret_cast<const char*>( p ), n, cps ) )
									n = ( ( fd.flags & FL_TRUNCATED ) != 0u && cps > fd.bound ) ? fd.bound : cps;
							}
						bit_pos += masked ? ceil_log2_u32( fd.bound )
						                  : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
					}
				const bool elem_opt = ( ( F & FEAT_ELEM_OPT ) != 0 ) && ( ( fd.flags & FL_ELEM_OPT ) != 0u );
				const bool sparse_elem = ( ( F & FEAT_SPARSE ) != 0 ) && ( ( fd.flags & FL_SPARSE ) != 0u );
				if ( elem_opt || sparse_elem || fd.op == OP_NESTED || fd.op == OP_VARUINT || fd.op == OP_VARSINT ||
				     fd.op == OP_ENUM_VU || fd.op == OP_ENUM_VS )
				{
					for ( size_t i = 0; i < n; ++i )
						measure_elem_at( td, fd, esz, p + i * stride, bit_pos );
				}
				else
				{
					bit_pos += n * fd.param;
				}
				return;
			}
		measure_elem_at( td, fd, esz, p, bit_pos );
	}

	static void measure_msg_body_at( const type_desc& td, const uint8_t* obj, bool use_masked, uint32_t mask, size_t& bit_pos ) noexcept
	{
		if ( td.meta_bits > 0u )
		{
			bit_pos += 1u;
			if ( use_masked && td.meta_bits > 1u )
				bit_pos += td.meta_bits;
		}
		uint8_t midx = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
		{
			const field_desc& fd = td.fields[i];
			const bool maskable = ( fd.flags & FL_MASKABLE ) != 0u;
			bool present = true;
			if ( maskable )
			{
				present = !use_masked || ( ( ( mask >> midx ) & 1u ) != 0u );
				++midx;
			}
			if ( present )
				measure_field_at( td, fd, obj + fd.offset, use_masked && maskable, bit_pos );
		}
	}

	static void select_msg_mode( const type_desc& td, const uint8_t* obj, size_t cur_bit_pos, bool& use_masked, uint32_t& mask ) noexcept
	{
		if constexpr ( ( F & FEAT_PAD_ALIGN ) != 0 )
			if ( td.has_align() )
			{
				mask = 0;
				uint8_t midx = 0;
				for ( uint8_t i = 0; i < td.count; ++i )
				{
					const field_desc& fd = td.fields[i];
					if ( ( fd.flags & FL_MASKABLE ) == 0u )
						continue;
					if ( !is_zero_field( td, fd, obj + fd.offset ) )
						mask |= uint32_t{ 1 } << midx;
					++midx;
				}
				if ( td.meta_bits == 1u && mask != 0u )
				{
					use_masked = false;
					return;
				}
				size_t end0 = cur_bit_pos;
				size_t end1 = cur_bit_pos;
				measure_msg_body_at( td, obj, false, ~uint32_t{ 0 }, end0 );
				measure_msg_body_at( td, obj, true, mask, end1 );
				use_masked = ( end1 < end0 );
				return;
			}
		static_cast<void>( cur_bit_pos );
		select_msg_mode_fast( td, obj, use_masked, mask );
	}

	BISTRO_SIZE_NOINLINE static void measure_type_at( const type_desc& td, const uint8_t* obj, size_t& bit_pos ) noexcept
	{
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.type_kind() == TK_UNION )
			{
				const uint8_t act = obj[td.tag_or_zero];
				bit_pos += td.meta_bits;
				if ( act < td.count )
					measure_field_at( td, td.fields[act], obj, false, bit_pos );
				return;
			}
		if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
			if ( td.type_kind() == TK_MESSAGE && td.meta_bits > 0 )
			{
				bool use_masked = false;
				uint32_t mask = 0;
				select_msg_mode( td, obj, bit_pos, use_masked, mask );
				measure_msg_body_at( td, obj, use_masked, mask, bit_pos );
				return;
			}
		for ( uint8_t i = 0; i < td.count; ++i )
			measure_field_at( td, td.fields[i], obj + td.fields[i].offset, false, bit_pos );
	}

	[[nodiscard]] static size_t measure_type( const type_desc& td, const uint8_t* obj ) noexcept
	{
		size_t bit_pos = 0;
		measure_type_at( td, obj, bit_pos );
		return bit_pos;
	}

	static void write_leb128( fast_writer& w, uint64_t v, uint8_t max_bytes ) noexcept
	{
		const size_t mc = leb128_max_chunks( max_bytes );
		for ( size_t c = 0; c + 1u < mc; ++c )
		{
			if ( v < 0x80u )
			{
				w.write_bits32( static_cast<uint32_t>( v ), 8u );
				return;
			}
			w.write_bits32( static_cast<uint32_t>( ( v & 0x7Fu ) | 0x80u ), 8u );
			v >>= 7u;
		}
		w.write_bits32( static_cast<uint32_t>( v ), leb128_rem_bits( max_bytes ) );
	}

	[[nodiscard]] static error write_base( fast_writer& w, const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p ) noexcept
	{
		const bool clamped = ( ( F & FEAT_CLAMPED ) != 0 ) && ( ( fd.flags & FL_CLAMPED ) != 0u );
		switch ( fd.op )
		{
			case OP_UNIT: return ok_sentinel();
			case OP_BOOL:
				w.write_bits32( p[0] != 0 ? 1u : 0u, 1u );
				return ok_sentinel();
			case OP_UBITS: {
				uint64_t v = load_le( p, esz );
				if ( fd.param < 64u && ( v >> fd.param ) != 0u )
				{
					if ( !clamped )
						return error::OUT_OF_RANGE;
					v = ( uint64_t{ 1 } << fd.param ) - 1u;
				}
				write_u( w, v, fd.param );
				return ok_sentinel();
			}
			case OP_SBITS:
				if constexpr ( ( F & FEAT_SBITS ) != 0 )
				{
					int64_t v = load_le_s( p, esz );
					if ( fd.param < 64u )
					{
						const int64_t half = int64_t{ 1 } << ( fd.param - 1u );
						if ( v < -half )
						{
							if ( !clamped )
								return error::OUT_OF_RANGE;
							v = -half;
						}
						else if ( v >= half )
						{
							if ( !clamped )
								return error::OUT_OF_RANGE;
							v = half - 1;
						}
					}
					write_u( w, static_cast<uint64_t>( v ), fd.param );
					return ok_sentinel();
				}
				break;
			case OP_RANGE_U:
				if constexpr ( ( F & FEAT_RANGE ) != 0 )
				{
					const range_desc& rd = *td.subs[fd.sub_idx].range;
					const auto umin = static_cast<uint64_t>( rd.min_val );
					const auto umax = static_cast<uint64_t>( rd.max_val );
					uint64_t v = load_le( p, esz );
					if ( v < umin )
					{
						if ( !clamped )
							return error::OUT_OF_RANGE;
						v = umin;
					}
					else if ( v > umax )
					{
						if ( !clamped )
							return error::OUT_OF_RANGE;
						v = umax;
					}
					write_u( w, v - umin, fd.param );
					return ok_sentinel();
				}
				break;
			case OP_RANGE_S:
				if constexpr ( ( F & FEAT_RANGE ) != 0 )
				{
					const range_desc& rd = *td.subs[fd.sub_idx].range;
					int64_t v = load_le_s( p, esz );
					if ( v < rd.min_val )
					{
						if ( !clamped )
							return error::OUT_OF_RANGE;
						v = rd.min_val;
					}
					else if ( v > rd.max_val )
					{
						if ( !clamped )
							return error::OUT_OF_RANGE;
						v = rd.max_val;
					}
					const uint64_t raw = static_cast<uint64_t>( v ) - static_cast<uint64_t>( rd.min_val );
					write_u( w, raw, fd.param );
					return ok_sentinel();
				}
				break;
			case OP_VARUINT:
			case OP_VARSINT:
			case OP_ENUM_VU:
			case OP_ENUM_VS:
				if constexpr ( ( F & ( FEAT_VARUINT | FEAT_VARSINT ) ) != 0 )
				{
					const bool is_enum = ( fd.op == OP_ENUM_VU || fd.op == OP_ENUM_VS );
					const bool is_signed = ( fd.op == OP_VARSINT || fd.op == OP_ENUM_VS );
					uint64_t v = load_le( p, esz );
					if constexpr ( ( F & FEAT_VARSINT ) != 0 )
						if ( is_signed )
						{
							const int64_t sv = load_le_s( p, esz );
							if constexpr ( ( F & FEAT_ENUM ) != 0 )
								if ( is_enum && !td.subs[fd.sub_idx].fn( static_cast<uint64_t>( sv ) ) )
									return error::OUT_OF_RANGE;
							v = zigzag_enc_raw( sv, esz );
						}
					if constexpr ( ( F & FEAT_ENUM ) != 0 )
						if ( is_enum && !is_signed && !td.subs[fd.sub_idx].fn( v ) )
							return error::OUT_OF_RANGE;
					if ( fd.param < 8u && ( v >> ( 8u * fd.param ) ) != 0 )
						return error::OUT_OF_RANGE;
					write_leb128( w, v, fd.param );
					return ok_sentinel();
				}
				break;
			case OP_QNORM:
				if constexpr ( ( F & FEAT_QNORM ) != 0 )
				{
					const quant_desc& qd = *td.subs[fd.sub_idx].quant;
					const float x = std::bit_cast<float>( static_cast<uint32_t>( load_le( p, 4 ) ) );
					uint32_t q = 0;
					if ( !quantize_qnorm( qd, x, clamped, q ) )
						return error::OUT_OF_RANGE;
					w.write_bits32( q, fd.param );
					return ok_sentinel();
				}
				break;
			case OP_FIXED:
				if constexpr ( ( F & FEAT_FIXED_PT ) != 0 )
				{
					const quant_desc& qd = *td.subs[fd.sub_idx].quant;
					const float x = std::bit_cast<float>( static_cast<uint32_t>( load_le( p, 4 ) ) );
					uint32_t q = 0;
					if ( !quantize_fixed( qd, x, clamped, q ) )
						return error::OUT_OF_RANGE;
					w.write_bits32( q, fd.param );
					return ok_sentinel();
				}
				break;
			case OP_F16:
			case OP_F32:
			case OP_F64:
				if constexpr ( ( F & ( FEAT_F16 | FEAT_F32 | FEAT_F64 ) ) != 0 )
				{
					write_u( w, load_le( p, esz ), fd.param );
					return ok_sentinel();
				}
				break;
			case OP_ENUM:
			case OP_ENUM_S:
				if constexpr ( ( F & FEAT_ENUM ) != 0 )
				{
					const uint64_t raw = ( ( F & FEAT_SBITS ) != 0 && fd.op == OP_ENUM_S )
					                       ? static_cast<uint64_t>( load_le_s( p, esz ) )
					                       : load_le( p, esz );
					if ( !td.subs[fd.sub_idx].fn( raw ) )
						return error::OUT_OF_RANGE;
					write_u( w, raw, fd.param );
					return ok_sentinel();
				}
				break;
			case OP_FLAGS:
				if constexpr ( ( F & FEAT_FLAGS ) != 0 )
				{
					const uint64_t raw = load_le( p, esz );
					const uint64_t valid_mask = *td.subs[fd.sub_idx].mask_ptr;
					if ( ( raw & ~valid_mask ) != 0u )
						return error::OUT_OF_RANGE;
					write_u( w, raw, fd.param );
					return ok_sentinel();
				}
				break;
			case OP_NESTED:
				if constexpr ( ( F & FEAT_NESTED ) != 0 )
					return write_type( w, *td.subs[fd.sub_idx].td, p );
				break;
			default:
				break;
		}
		return ok_sentinel();
	}

	[[nodiscard]] static error write_elem( fast_writer& w, const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p ) noexcept
	{
		if constexpr ( ( F & FEAT_ELEM_OPT ) != 0 )
			if ( ( fd.flags & FL_ELEM_OPT ) != 0u )
			{
				const bool present = p[esz] != 0u;
				w.write_bits32( present ? 1u : 0u, 1u );
				if ( !present )
					return ok_sentinel();
			}
		if constexpr ( ( F & FEAT_SPARSE ) != 0 )
			if ( ( fd.flags & FL_SPARSE ) != 0u )
			{
				const bool z = is_zero_base( td, fd, esz, p );
				w.write_bits32( z ? 0u : 1u, 1u );
				if ( z )
					return ok_sentinel();
			}
		return write_base( w, td, fd, esz, p );
	}

	[[nodiscard]] static error write_field( fast_writer& w, const type_desc& td, const field_desc& fd, const uint8_t* p, bool masked ) noexcept
	{
		if constexpr ( ( F & FEAT_PAD_ALIGN ) != 0 )
		{
			if ( fd.op == OP_RESERVED )
			{
				write_u( w, 0u, fd.param );
				return ok_sentinel();
			}
			if ( fd.op == OP_ALIGN )
			{
				const size_t mask = static_cast<size_t>( fd.param ) - 1u;
				const auto pad = static_cast<uint8_t>( ( fd.param - ( w.bit_pos() & mask ) ) & mask );
				if ( pad > 0u )
					write_u( w, 0u, pad );
				return ok_sentinel();
			}
		}
		if constexpr ( ( F & FEAT_CONST_BITS ) != 0 )
			if ( fd.op == OP_CONST_BITS )
			{
				w.write_bits24( fd.const_bits24(), fd.param );
				return ok_sentinel();
			}
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( fd.flags & FL_OPTIONAL ) != 0u )
			{
				const bool present = p[optional_flag_offset( td, fd )] != 0;
				w.write_bits32( present ? 1u : 0u, 1u );
				if ( !present )
					return ok_sentinel();
				field_desc inner = fd;
				inner.flags = static_cast<uint8_t>( inner.flags & ~FL_OPTIONAL );
				return write_field( w, td, inner, p, false );
			}
		const size_t esz = elem_sz( td, fd );
		const size_t stride = elem_stride( td, fd, esz );
		if constexpr ( HasArray )
			if ( ( fd.flags & ( FL_FIXED | FL_BOUNDED ) ) != 0u )
			{
				const bool bounded = ( fd.flags & FL_BOUNDED ) != 0u;
				size_t n = fd.bound;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( bounded )
					{
						n = p[stride * fd.bound];
						if ( n > fd.bound )
							return error::OUT_OF_RANGE;
					}
				if constexpr ( ( F & FEAT_STRING ) != 0 )
					if ( fd.op == OP_STRING )
					{
						const auto* s = reinterpret_cast<const char*>( p );
						if ( !utf8_valid( s, n ) )
							return error::OUT_OF_RANGE;
						if ( bounded )
						{
							if ( masked && n == 0u )
								return error::OUT_OF_RANGE;
							const uint8_t lb = masked ? ceil_log2_u32( fd.bound )
							                          : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
							if ( lb > 0u )
								w.write_bits32( static_cast<uint32_t>( masked ? n - 1u : n ), lb );
						}
						w.write_bytes( p, n );
						return ok_sentinel();
					}
				if constexpr ( ( F & FEAT_ASCII ) != 0 )
					if ( fd.op == OP_ASCII )
					{
						const auto* s = reinterpret_cast<const char*>( p );
						size_t cps = 0;
						if ( !count_utf8_codepoints( s, n, cps ) )
							return error::OUT_OF_RANGE;
						if ( !bounded )
						{
							if ( cps != fd.bound )
								return error::OUT_OF_RANGE;
						}
						else
						{
							if ( cps > fd.bound )
							{
								if ( ( fd.flags & FL_TRUNCATED ) == 0u )
									return error::OUT_OF_RANGE;
								cps = fd.bound;
							}
							if ( masked && cps == 0u )
								return error::OUT_OF_RANGE;
							const uint8_t lb = masked ? ceil_log2_u32( fd.bound )
							                          : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
							if ( lb > 0u )
								w.write_bits32( static_cast<uint32_t>( masked ? cps - 1u : cps ), lb );
						}
						const bool clamp_ascii = ( ( F & FEAT_CLAMPED ) != 0 ) && ( ( fd.flags & FL_CLAMPED ) != 0u );
						size_t idx = 0;
						for ( size_t k = 0; k < cps; ++k )
						{
							uint32_t cp = 0;
							static_cast<void>( utf8_next_cp( s, n, idx, cp ) );
							if ( cp < 0x20u || cp > 0x7Eu )
							{
								if ( !clamp_ascii )
									return error::OUT_OF_RANGE;
								cp = 0x3Fu; // '?'
							}
							w.write_bits32( cp, 7u );
						}
						return ok_sentinel();
					}
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( bounded )
					{
						if ( masked && n == 0u )
							return error::OUT_OF_RANGE;
						const uint8_t lb = masked ? ceil_log2_u32( fd.bound )
						                          : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
						if ( lb > 0u )
							w.write_bits32( static_cast<uint32_t>( masked ? n - 1u : n ), lb );
					}
				if ( fd.op == OP_UBITS && fd.param == 8u && ( fd.flags & ( FL_SPARSE | FL_ELEM_OPT ) ) == 0u )
				{
					w.write_bytes( p, n );
					return ok_sentinel();
				}
				for ( size_t i = 0; i < n; ++i )
				{
					const error err = write_elem( w, td, fd, esz, p + i * stride );
					if ( !is_ok( err ) )
						return err;
				}
				return ok_sentinel();
			}
		return write_elem( w, td, fd, esz, p );
	}

	BISTRO_SIZE_NOINLINE [[nodiscard]] static error write_type( fast_writer& w, const type_desc& td, const uint8_t* obj ) noexcept
	{
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.type_kind() == TK_UNION )
			{
				const uint8_t act = obj[td.tag_or_zero];
				if ( act >= td.count )
					return error::OUT_OF_RANGE;
				if ( td.meta_bits > 0 )
					w.write_bits32( act, td.meta_bits );
				return write_field( w, td, td.fields[act], obj, false );
			}
		bool use_masked = false;
		uint32_t mask = ~uint32_t{ 0 };
		if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
			if ( td.type_kind() == TK_MESSAGE && td.meta_bits > 0 )
			{
				select_msg_mode( td, obj, w.bit_pos(), use_masked, mask );
				w.write_bits32( use_masked ? 1u : 0u, 1u );
				if ( use_masked && td.meta_bits > 1u )
					w.write_bits32( mask, td.meta_bits );
			}
		uint8_t midx = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
		{
			const field_desc& fd = td.fields[i];
			const bool maskable = ( fd.flags & FL_MASKABLE ) != 0u;
			bool present = true;
			if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
				if ( maskable )
				{
					present = !use_masked || ( ( ( mask >> midx ) & 1u ) != 0 );
					++midx;
				}
			if ( !present )
				continue;
			const error err = write_field( w, td, fd, obj + fd.offset, use_masked && maskable );
			if ( !is_ok( err ) )
				return err;
		}
		return ok_sentinel();
	}

	static void zero_field( const type_desc& td, const field_desc& fd, uint8_t* p ) noexcept
	{
		if constexpr ( ( F & FEAT_PAD_ALIGN ) != 0 )
			if ( fd.op == OP_RESERVED || fd.op == OP_ALIGN )
				return;
		if constexpr ( ( F & FEAT_CONST_BITS ) != 0 )
			if ( fd.op == OP_CONST_BITS )
				return;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( fd.flags & FL_OPTIONAL ) != 0u )
			{
				p[optional_flag_offset( td, fd )] = 0;
				return;
			}
		const size_t esz = elem_sz( td, fd );
		const size_t stride = elem_stride( td, fd, esz );
		if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
			if ( ( fd.flags & FL_BOUNDED ) != 0u )
			{
				p[stride * fd.bound] = 0;
				return;
			}
		size_t n = 1u;
		if constexpr ( ( F & FEAT_FIXED ) != 0 )
			if ( ( fd.flags & FL_FIXED ) != 0u )
				n = fd.bound;
		if constexpr ( ( F & FEAT_ELEM_OPT ) != 0 )
			if ( ( fd.flags & FL_ELEM_OPT ) != 0u )
			{
				for ( size_t i = 0; i < n; ++i )
					( p + i * stride )[esz] = 0u;
				return;
			}
		for ( size_t i = 0; i < n; ++i )
			zero_base( td, fd, esz, p + i * esz );
	}

	static void zero_base( const type_desc& td, const field_desc& fd, size_t esz, uint8_t* p ) noexcept
	{
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( fd.op == OP_NESTED )
			{
				zero_type( *td.subs[fd.sub_idx].td, p );
				return;
			}
		store_le( p, esz, 0 );
	}

	static void zero_type( const type_desc& td, uint8_t* obj ) noexcept
	{
		for ( uint8_t i = 0; i < td.count; ++i )
			zero_field( td, td.fields[i], obj + td.fields[i].offset );
	}

	[[nodiscard]] static error read_leb128( fast_reader& r, uint8_t max_bytes, uint64_t& out ) noexcept
	{
		const size_t mc = leb128_max_chunks( max_bytes );
		uint64_t u = 0;
		uint8_t shift = 0;
		for ( size_t c = 0; c + 1u < mc; ++c )
		{
			const uint32_t b = r.read_bits32( 8u );
			if ( r.eof )
				return error::UNEXPECTED_EOF;
			u |= static_cast<uint64_t>( b & 0x7Fu ) << shift;
			if ( ( b & 0x80u ) == 0u )
			{
				if ( c > 0u && ( b & 0x7Fu ) == 0u )
					return error::INVALID_VARINT;
				out = u;
				return ok_sentinel();
			}
			shift = static_cast<uint8_t>( shift + 7u );
		}
		const uint32_t b = r.read_bits32( leb128_rem_bits( max_bytes ) );
		if ( r.eof )
			return error::UNEXPECTED_EOF;
		if ( b == 0u )
			return error::INVALID_VARINT;
		u |= static_cast<uint64_t>( b ) << shift;
		out = u;
		return ok_sentinel();
	}

	[[nodiscard]] static error read_base( fast_reader& r, const type_desc& td, const field_desc& fd, size_t esz, uint8_t* p ) noexcept
	{
		switch ( fd.op )
		{
			case OP_UNIT: return ok_sentinel();
			case OP_BOOL:
				p[0] = static_cast<uint8_t>( r.read_bits32( 1u ) );
				return ok_sentinel();
			case OP_UBITS:
			case OP_F16:
			case OP_F32:
			case OP_F64:
				store_le( p, esz, read_u( r, fd.param ) );
				return ok_sentinel();
			case OP_SBITS:
				if constexpr ( ( F & FEAT_SBITS ) != 0 )
				{
					uint64_t raw = read_u( r, fd.param );
					if ( fd.param < 64 && ( raw & ( uint64_t{ 1 } << ( fd.param - 1u ) ) ) != 0 )
						raw |= ~( ( uint64_t{ 1 } << fd.param ) - 1u );
					store_le( p, esz, raw );
					return ok_sentinel();
				}
				break;
			case OP_RANGE_U:
			case OP_RANGE_S:
				if constexpr ( ( F & FEAT_RANGE ) != 0 )
				{
					const range_desc& rd = *td.subs[fd.sub_idx].range;
					const uint64_t raw = read_u( r, fd.param );
					if ( r.eof )
						return error::UNEXPECTED_EOF;
					if ( raw > rd.span )
						return error::OUT_OF_RANGE;
					store_le( p, esz, static_cast<uint64_t>( rd.min_val ) + raw );
					return ok_sentinel();
				}
				break;
			case OP_VARUINT:
			case OP_VARSINT:
			case OP_ENUM_VU:
			case OP_ENUM_VS:
				if constexpr ( ( F & ( FEAT_VARUINT | FEAT_VARSINT ) ) != 0 )
				{
					uint64_t u = 0;
					const error lerr = read_leb128( r, fd.param, u );
					if ( !is_ok( lerr ) )
						return lerr;
					if constexpr ( ( F & FEAT_VARSINT ) != 0 )
						if ( fd.op == OP_VARSINT || fd.op == OP_ENUM_VS )
							u = zigzag_dec_raw( u );
					if constexpr ( ( F & FEAT_ENUM ) != 0 )
						if ( ( fd.op == OP_ENUM_VU || fd.op == OP_ENUM_VS ) && !td.subs[fd.sub_idx].fn( u ) )
							return error::INVALID_ENUM;
					store_le( p, esz, u );
					return ok_sentinel();
				}
				break;
			case OP_QNORM:
				if constexpr ( ( F & FEAT_QNORM ) != 0 )
				{
					const quant_desc& qd = *td.subs[fd.sub_idx].quant;
					const uint32_t raw = r.read_bits32( fd.param );
					if ( r.eof )
						return error::UNEXPECTED_EOF;
					float f = 0.0f;
					if ( !dequantize_qnorm( qd, fd.param, raw, f ) )
						return error::OUT_OF_RANGE;
					store_le( p, 4, std::bit_cast<uint32_t>( f ) );
					return ok_sentinel();
				}
				break;
			case OP_FIXED:
				if constexpr ( ( F & FEAT_FIXED_PT ) != 0 )
				{
					const quant_desc& qd = *td.subs[fd.sub_idx].quant;
					const uint32_t raw = r.read_bits32( fd.param );
					if ( r.eof )
						return error::UNEXPECTED_EOF;
					float f = 0.0f;
					if ( !dequantize_fixed( qd, raw, f ) )
						return error::OUT_OF_RANGE;
					store_le( p, 4, std::bit_cast<uint32_t>( f ) );
					return ok_sentinel();
				}
				break;
			case OP_ENUM:
			case OP_ENUM_S:
				if constexpr ( ( F & FEAT_ENUM ) != 0 )
				{
					uint64_t raw = read_u( r, fd.param );
					if ( r.eof )
						return error::UNEXPECTED_EOF;
					if constexpr ( ( F & FEAT_SBITS ) != 0 )
						if ( fd.op == OP_ENUM_S && fd.param < 64 &&
						     ( raw & ( uint64_t{ 1 } << ( fd.param - 1u ) ) ) != 0 )
							raw |= ~( ( uint64_t{ 1 } << fd.param ) - 1u );
					if ( !td.subs[fd.sub_idx].fn( raw ) )
						return error::INVALID_ENUM;
					store_le( p, esz, raw );
					return ok_sentinel();
				}
				break;
			case OP_FLAGS:
				if constexpr ( ( F & FEAT_FLAGS ) != 0 )
				{
					const uint64_t raw = read_u( r, fd.param );
					if ( r.eof )
						return error::UNEXPECTED_EOF;
					const uint64_t valid_mask = *td.subs[fd.sub_idx].mask_ptr;
					if ( ( raw & ~valid_mask ) != 0u )
						return error::OUT_OF_RANGE;
					store_le( p, esz, raw );
					return ok_sentinel();
				}
				break;
			case OP_NESTED:
				if constexpr ( ( F & FEAT_NESTED ) != 0 )
					return read_type( r, *td.subs[fd.sub_idx].td, p );
				break;
			default:
				break;
		}
		return ok_sentinel();
	}

	[[nodiscard]] static error read_elem( fast_reader& r, const type_desc& td, const field_desc& fd, size_t esz, uint8_t* p ) noexcept
	{
		if constexpr ( ( F & FEAT_ELEM_OPT ) != 0 )
			if ( ( fd.flags & FL_ELEM_OPT ) != 0u )
			{
				const bool present = ( r.read_bits32( 1u ) != 0u );
				if ( r.eof )
					return error::UNEXPECTED_EOF;
				p[esz] = present ? 1u : 0u;
				if ( !present )
					return ok_sentinel();
			}
		if constexpr ( ( F & FEAT_SPARSE ) != 0 )
			if ( ( fd.flags & FL_SPARSE ) != 0u )
			{
				const bool nz = ( r.read_bits32( 1u ) != 0u );
				if ( r.eof )
					return error::UNEXPECTED_EOF;
				if ( !nz )
				{
					zero_base( td, fd, esz, p );
					return ok_sentinel();
				}
			}
		return read_base( r, td, fd, esz, p );
	}

	[[nodiscard]] static error read_field( fast_reader& r, const type_desc& td, const field_desc& fd, uint8_t* p, bool masked ) noexcept
	{
		if constexpr ( ( F & FEAT_PAD_ALIGN ) != 0 )
		{
			if ( fd.op == OP_RESERVED )
			{
				const uint64_t pad = read_u( r, fd.param );
				if ( r.eof )
					return error::UNEXPECTED_EOF;
				if ( pad != 0u )
					return error::INVALID_PADDING;
				return ok_sentinel();
			}
			if ( fd.op == OP_ALIGN )
			{
				const size_t mask = static_cast<size_t>( fd.param ) - 1u;
				const auto pad_bits = static_cast<uint8_t>( ( fd.param - ( r.bit_pos() & mask ) ) & mask );
				if ( pad_bits > 0u )
				{
					const uint64_t pad = read_u( r, pad_bits );
					if ( r.eof )
						return error::UNEXPECTED_EOF;
					if ( pad != 0u )
						return error::INVALID_PADDING;
				}
				return ok_sentinel();
			}
		}
		if constexpr ( ( F & FEAT_CONST_BITS ) != 0 )
			if ( fd.op == OP_CONST_BITS )
			{
				const uint32_t raw = r.read_bits24( fd.param );
				if ( r.eof )
					return error::UNEXPECTED_EOF;
				return ( raw == fd.const_bits24() ) ? ok_sentinel() : error::INVALID_CONSTANT;
			}
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( fd.flags & FL_OPTIONAL ) != 0u )
			{
				const size_t flag_off = optional_flag_offset( td, fd );
				const bool present = ( r.read_bits32( 1u ) != 0u );
				if ( r.eof )
					return error::UNEXPECTED_EOF;
				p[flag_off] = present ? 1u : 0u;
				if ( !present )
					return ok_sentinel();
				field_desc inner = fd;
				inner.flags = static_cast<uint8_t>( inner.flags & ~FL_OPTIONAL );
				return read_field( r, td, inner, p, false );
			}
		const size_t esz = elem_sz( td, fd );
		const size_t stride = elem_stride( td, fd, esz );
		if constexpr ( HasArray )
			if ( ( fd.flags & ( FL_FIXED | FL_BOUNDED ) ) != 0u )
			{
				uint32_t n = fd.bound;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( ( fd.flags & FL_BOUNDED ) != 0u )
					{
						const uint8_t lb =
						  masked ? ceil_log2_u32( fd.bound ) : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
						n = ( lb > 0u ) ? r.read_bits32( lb ) : 0u;
						if ( r.eof )
							return error::UNEXPECTED_EOF;
						if ( masked )
							++n;
						if ( n > fd.bound )
							return error::INVALID_LENGTH;
						p[stride * fd.bound] = static_cast<uint8_t>( n );
					}
				if constexpr ( ( F & FEAT_STRING ) != 0 )
					if ( fd.op == OP_STRING )
					{
						r.read_bytes( p, n );
						if ( r.eof )
							return error::UNEXPECTED_EOF;
						if ( !utf8_valid( reinterpret_cast<const char*>( p ), n ) )
							return error::OUT_OF_RANGE;
						return ok_sentinel();
					}
				if constexpr ( ( F & FEAT_ASCII ) != 0 )
					if ( fd.op == OP_ASCII )
					{
						for ( uint32_t i = 0; i < n; ++i )
						{
							const uint32_t ch = r.read_bits32( 7u );
							if ( r.eof )
								return error::UNEXPECTED_EOF;
							if ( ch < 0x20u || ch > 0x7Eu )
								return error::OUT_OF_RANGE;
							p[i] = static_cast<uint8_t>( ch );
						}
						return ok_sentinel();
					}
				if ( fd.op == OP_UBITS && fd.param == 8u && ( fd.flags & ( FL_SPARSE | FL_ELEM_OPT ) ) == 0u )
				{
					r.read_bytes( p, n );
					return r.eof ? error::UNEXPECTED_EOF : ok_sentinel();
				}
				for ( uint32_t i = 0; i < n; ++i )
				{
					const error err = read_elem( r, td, fd, esz, p + i * stride );
					if ( r.eof )
						return error::UNEXPECTED_EOF;
					if ( !is_ok( err ) )
						return err;
				}
				return ok_sentinel();
			}
		return read_elem( r, td, fd, esz, p );
	}

	BISTRO_SIZE_NOINLINE [[nodiscard]] static error read_type( fast_reader& r, const type_desc& td, uint8_t* obj ) noexcept
	{
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.type_kind() == TK_UNION )
			{
				const uint32_t idx = ( td.meta_bits > 0u ) ? r.read_bits32( td.meta_bits ) : 0u;
				if ( r.eof )
					return error::UNEXPECTED_EOF;
				if ( idx >= td.count )
					return error::INVALID_TAG;
				obj[td.tag_or_zero] = static_cast<uint8_t>( idx );
				return read_field( r, td, td.fields[idx], obj, false );
			}
		bool masked_mode = false;
		uint32_t mask = ~uint32_t{ 0 };
		if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
			if ( td.type_kind() == TK_MESSAGE && td.meta_bits > 0 )
			{
				masked_mode = ( r.read_bits32( 1u ) != 0u );
				if ( masked_mode )
					mask = ( td.meta_bits == 1u ) ? 0u : r.read_bits32( td.meta_bits );
				if ( r.eof )
					return error::UNEXPECTED_EOF;
			}
		uint8_t midx = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
		{
			const field_desc& fd = td.fields[i];
			const bool maskable = ( fd.flags & FL_MASKABLE ) != 0u;
			bool present = true;
			if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
				if ( maskable )
				{
					present = !masked_mode || ( ( ( mask >> midx ) & 1u ) != 0 );
					++midx;
				}
			if ( !present )
			{
				zero_field( td, fd, obj + fd.offset );
				continue;
			}
			const error err = read_field( r, td, fd, obj + fd.offset, masked_mode && maskable );
			if ( r.eof )
				return error::UNEXPECTED_EOF;
			if ( !is_ok( err ) )
				return err;
		}
		return ok_sentinel();
	}

	BISTRO_SIZE_NOINLINE [[nodiscard]] static std::expected<size_t, error> encode_raw(
	  const type_desc& td, const uint8_t* obj, std::span<uint8_t> out ) noexcept
	{
		const auto cap = static_cast<uint8_t>( out.size() > 255u ? 255u : out.size() );
		fast_writer w( out.data(), cap );
		const error err = write_type( w, td, obj );
		if ( !is_ok( err ) )
			return std::unexpected( err );
		return w.finish();
	}

	BISTRO_SIZE_NOINLINE [[nodiscard]] static std::expected<size_t, error> decode_raw(
	  std::span<const uint8_t> in, const type_desc& td, uint8_t* obj ) noexcept
	{
		const auto cap = static_cast<uint16_t>( in.size() > 0xFFFFu ? 0xFFFFu : in.size() );
		fast_reader r( in.data(), cap );
		const error err = read_type( r, td, obj );
		if ( r.eof )
			return std::unexpected( error::UNEXPECTED_EOF );
		if ( !is_ok( err ) )
			return std::unexpected( err );
		return r.finish();
	}
};

} // namespace detail

////////////////////////////////////////////////////////////////////////////////

/// Returns `true` when `msg` represents the zero/default value for zero-suppression.
template <typename T>
[[nodiscard]] bool is_zero( const T& msg ) noexcept
{
	return detail::engine<traits<T>::features>::is_zero_type( traits<T>::desc, reinterpret_cast<const uint8_t*>( &msg ) );
}

/// Returns the exact encoded length of `msg` in bits.
template <typename T>
[[nodiscard]] size_t encoded_bits( const T& msg ) noexcept
{
	return detail::engine<traits<T>::features>::measure_type( traits<T>::desc, reinterpret_cast<const uint8_t*>( &msg ) );
}

/// Returns the exact encoded length of `msg` in bytes (`ceil(encoded_bits(msg) / 8)`).
template <typename T>
[[nodiscard]] size_t encoded_size( const T& msg ) noexcept
{
	return ( encoded_bits( msg ) + 7u ) / 8u;
}

/// Encodes `msg` into `out` and returns the number of bytes written (or a `bistro::error`).
template <typename T>
[[nodiscard]] std::expected<size_t, error> encode( const T& msg, std::span<uint8_t> out ) noexcept
{
	return detail::engine<traits<T>::features>::encode_raw(
	  traits<T>::desc, reinterpret_cast<const uint8_t*>( &msg ), out );
}

/// Decodes `in` into `msg` and returns the number of bytes consumed (or a `bistro::error`).
template <typename T>
[[nodiscard]] std::expected<size_t, error> decode( std::span<const uint8_t> in, T& msg ) noexcept
{
	return detail::engine<traits<T>::features>::decode_raw(
	  in, traits<T>::desc, reinterpret_cast<uint8_t*>( &msg ) );
}

} // namespace bistro
