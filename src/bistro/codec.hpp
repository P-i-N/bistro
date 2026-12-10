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
	FEAT_NONE     = 0u,
	FEAT_MSG_MASK = 1u << 0,
	FEAT_UNION    = 1u << 1,
	FEAT_NESTED   = 1u << 2,
	FEAT_OPTIONAL = 1u << 3,
	FEAT_FIXED    = 1u << 4,
	FEAT_BOUNDED  = 1u << 5,
	FEAT_ENUM     = 1u << 6,
	FEAT_SBITS    = 1u << 7,
	FEAT_BITS64   = 1u << 8,
	FEAT_VARUINT  = 1u << 9,
	FEAT_VARSINT  = 1u << 10,
	FEAT_UNORM    = 1u << 11,
	FEAT_SNORM    = 1u << 12,
	FEAT_F16      = 1u << 13,
	FEAT_F32      = 1u << 14,
	FEAT_F64      = 1u << 15,
	FEAT_ALL      = 0xFFFFu,
};

namespace detail {

enum op_kind : uint8_t
{
	OP_UNIT    = 0,
	OP_BOOL    = 1,
	OP_UBITS   = 2,
	OP_SBITS   = 3,
	OP_VARUINT = 4,
	OP_VARSINT = 5,
	OP_UNORM   = 6,
	OP_SNORM   = 7,
	OP_F16     = 8,
	OP_F32     = 9,
	OP_F64     = 10,
	OP_ENUM    = 11,
	OP_NESTED  = 12,
	OP_ENUM_S  = 13,
	OP_ENUM_VU = 14,
	OP_ENUM_VS = 15,
};

inline constexpr uint8_t FL_MASKABLE = 0x10u;
inline constexpr uint8_t FL_OPTIONAL = 0x20u;
inline constexpr uint8_t FL_FIXED    = 0x40u;
inline constexpr uint8_t FL_BOUNDED  = 0x80u;

enum type_kind : uint8_t
{
	TK_STRUCT  = 0,
	TK_MESSAGE = 1,
	TK_UNION   = 2,
};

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

union sub_ref
{
	const type_desc* td;
	enum_valid_fn fn;
};

/// 8-byte ROM descriptor for one struct/message field or union variant.
/// Note: `bytes[..Max]` is represented directly as `OP_UBITS | FL_BOUNDED` (`param = 8`, `bound = Max`).
struct field_desc
{
	uint8_t op;      // op_kind | FL_*
	uint8_t param;   // bit width W (1..64) or varint max_bytes (2, 4, 8)
	uint16_t sub_idx;
	uint16_t offset; // byte offset in parent struct (0 for union variants)
	uint16_t bound;  // N for fixed_array, Max for bounded_array / bytes
};

/// Compact ROM descriptor for a `struct`, `message`, or `union`.
struct type_desc
{
	uint8_t kind;        // TK_STRUCT / TK_MESSAGE / TK_UNION
	uint8_t meta_bits;   // mask_bits (message) or tag_bits (union)
	uint8_t count;       // field or variant count
	uint8_t align_flags; // bit 0: can_be_zero; bits 1..7: alignof(T)
	uint16_t sizeof_t;   // sizeof(T)
	uint16_t tag_offset; // union Tag byte offset
	const field_desc* fields;
	const sub_ref* subs;
};

[[nodiscard]] constexpr uint8_t pack_align_flags( size_t align_t, bool can_be_zero ) noexcept
{
	return static_cast<uint8_t>( ( align_t << 1u ) | ( can_be_zero ? 1u : 0u ) );
}

////////////////////////////////////////////////////////////////////////////////

[[nodiscard]] inline uint64_t load_le( const uint8_t* p, size_t sz ) noexcept
{
	uint64_t v = 0;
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
	for ( size_t i = 0; i < sz; ++i )
		p[i] = static_cast<uint8_t>( v >> ( 8u * i ) );
}

[[nodiscard]] inline uint8_t ceil_log2_u32( uint32_t n ) noexcept
{
	return n <= 1u ? 0u : static_cast<uint8_t>( std::bit_width( n - 1u ) );
}

inline void elem_layout( const type_desc& td, const field_desc& fd, size_t& esz, size_t& ealign ) noexcept
{
	switch ( fd.op & 0x0Fu )
	{
		case OP_UNIT:
			esz = 0;
			ealign = 1;
			return;
		case OP_BOOL:
			esz = 1;
			ealign = 1;
			return;
		case OP_F16:
			esz = 2;
			ealign = alignof( float16 );
			return;
		case OP_F32:
		case OP_UNORM:
		case OP_SNORM:
			esz = 4;
			ealign = alignof( float );
			return;
		case OP_F64:
			esz = 8;
			ealign = alignof( double );
			return;
		case OP_VARUINT:
		case OP_VARSINT:
		case OP_ENUM_VU:
		case OP_ENUM_VS:
			esz = fd.param;
			ealign = fd.param == 2 ? alignof( uint16_t ) : ( fd.param == 4 ? alignof( uint32_t ) : alignof( uint64_t ) );
			return;
		case OP_NESTED: {
			const type_desc* sub = td.subs[fd.sub_idx].td;
			esz = sub->sizeof_t;
			ealign = static_cast<size_t>( sub->align_flags >> 1u );
			return;
		}
		default: // OP_UBITS, OP_SBITS, OP_ENUM, OP_ENUM_S
			esz = fd.param <= 8 ? 1 : ( fd.param <= 16 ? 2 : ( fd.param <= 32 ? 4 : 8 ) );
			ealign = esz == 1 ? 1 : ( esz == 2 ? alignof( uint16_t ) : ( esz == 4 ? alignof( uint32_t ) : alignof( uint64_t ) ) );
			return;
	}
}

[[nodiscard]] inline size_t seq_count_offset( size_t esz, uint16_t max_n ) noexcept
{
	const size_t raw = esz * max_n;
	return max_n <= 255u ? raw : ( ( raw + 1u ) & ~size_t{ 1 } );
}

[[nodiscard]] inline size_t optional_flag_offset( const type_desc& td, const field_desc& fd ) noexcept
{
	size_t esz = 0;
	size_t ealign = 1;
	elem_layout( td, fd, esz, ealign );
	const uint8_t flags = fd.op & 0xF0u;
	if ( ( flags & FL_FIXED ) != 0 )
		return esz * fd.bound;
	if ( ( flags & FL_BOUNDED ) != 0 )
	{
		const size_t c_off = seq_count_offset( esz, fd.bound );
		const size_t c_sz = fd.bound <= 255u ? 1u : 2u;
		const size_t c_align = fd.bound <= 255u ? 1u : alignof( uint16_t );
		const size_t align = ealign > c_align ? ealign : c_align;
		return ( c_off + c_sz + align - 1u ) & ~( align - 1u );
	}
	return esz;
}

[[nodiscard]] inline size_t get_seq_count( const uint8_t* ptr, size_t c_off, uint16_t max_n ) noexcept
{
	return max_n <= 255u ? ptr[c_off] : static_cast<size_t>( load_le( ptr + c_off, 2 ) );
}

inline void set_seq_count( uint8_t* ptr, size_t c_off, uint16_t max_n, size_t cnt ) noexcept
{
	if ( max_n <= 255u )
		ptr[c_off] = static_cast<uint8_t>( cnt );
	else
		store_le( ptr + c_off, 2, cnt );
}

[[nodiscard]] inline uint64_t zigzag_enc_raw( int64_t v, size_t sz ) noexcept
{
	const auto bits = static_cast<uint8_t>( sz * 8u );
	const uint64_t mask = ( bits == 64 ) ? ~uint64_t{ 0 } : ( ( uint64_t{ 1 } << bits ) - 1u );
	return ( ( static_cast<uint64_t>( v ) << 1 ) ^ static_cast<uint64_t>( v >> 63 ) ) & mask;
}

////////////////////////////////////////////////////////////////////////////////

inline constexpr uint8_t kOkSentinel = 0xFFu;
[[nodiscard]] constexpr error ok_sentinel() noexcept { return static_cast<error>( kOkSentinel ); }
[[nodiscard]] constexpr bool is_ok( error e ) noexcept { return static_cast<uint8_t>( e ) == kOkSentinel; }
[[nodiscard]] constexpr error unwrap_err( const std::expected<void, error>& r ) noexcept
{
	return r ? ok_sentinel() : r.error();
}

template <uint32_t F>
struct engine
{
	static constexpr bool Has64 = ( F & FEAT_BITS64 ) != 0;
	static constexpr bool HasArray = ( F & ( FEAT_FIXED | FEAT_BOUNDED ) ) != 0;

	static bool write_u( bit_writer& w, uint64_t v, uint8_t count ) noexcept
	{
		if constexpr ( !Has64 )
			return w.write_bits32( static_cast<uint32_t>( v ), count );
		else
			return w.write_bits( v, count );
	}

	static std::expected<uint64_t, error> read_u( bit_reader& r, uint8_t count ) noexcept
	{
		if constexpr ( !Has64 )
		{
			const auto res = r.read_bits32( count );
			return res ? std::expected<uint64_t, error>( *res ) : std::unexpected( res.error() );
		}
		else
		{
			return r.read_bits( count );
		}
	}

	[[nodiscard]] static bool is_zero_base( const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p ) noexcept
	{
		const uint8_t kind = fd.op & 0x0Fu;
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( kind == OP_NESTED )
				return is_zero_type( *td.subs[fd.sub_idx].td, p );
		if constexpr ( ( F & FEAT_UNORM ) != 0 )
			if ( kind == OP_UNORM )
			{
				uint32_t b = static_cast<uint32_t>( load_le( p, 4 ) );
				return quantize_unorm_u( b == 0x80000000u ? 0u : b, fd.param ) == 0;
			}
		if constexpr ( ( F & FEAT_SNORM ) != 0 )
			if ( kind == OP_SNORM )
				return quantize_unorm_u( static_cast<uint32_t>( load_le( p, 4 ) ) & 0x7FFFFFFFu,
				                         static_cast<uint8_t>( fd.param - 1u ) ) == 0;
		if constexpr ( ( F & FEAT_F16 ) != 0 )
			if ( kind == OP_F16 )
				return ( load_le( p, 2 ) & 0x7FFFu ) == 0;
		if constexpr ( ( F & FEAT_F32 ) != 0 )
			if ( kind == OP_F32 )
				return ( load_le( p, 4 ) & 0x7FFFFFFFu ) == 0;
		if constexpr ( ( F & FEAT_F64 ) != 0 )
			if ( kind == OP_F64 )
				return ( load_le( p, 8 ) & 0x7FFFFFFFFFFFFFFFULL ) == 0;
		return load_le( p, esz ) == 0;
	}

	[[nodiscard]] static bool is_zero_field( const type_desc& td, const field_desc& fd, const uint8_t* p ) noexcept
	{
		const uint8_t flags = fd.op & 0xF0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( flags & FL_OPTIONAL ) != 0 )
				return p[optional_flag_offset( td, fd )] == 0;
		size_t esz = 0, ealign = 1;
		elem_layout( td, fd, esz, ealign );
		if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
			if ( ( flags & FL_BOUNDED ) != 0 )
				return get_seq_count( p, seq_count_offset( esz, fd.bound ), fd.bound ) == 0;
		if constexpr ( ( F & FEAT_FIXED ) != 0 )
			if ( ( flags & FL_FIXED ) != 0 )
			{
				for ( uint16_t i = 0; i < fd.bound; ++i )
					if ( !is_zero_base( td, fd, esz, p + i * esz ) )
						return false;
				return true;
			}
		return is_zero_base( td, fd, esz, p );
	}

	[[gnu::noinline]] [[nodiscard]] static bool is_zero_type( const type_desc& td, const uint8_t* obj ) noexcept
	{
		if ( ( td.align_flags & 1u ) == 0 )
			return false;
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.kind == TK_UNION )
				return false;
		for ( uint8_t i = 0; i < td.count; ++i )
			if ( !is_zero_field( td, td.fields[i], obj + td.fields[i].offset ) )
				return false;
		return true;
	}

	[[nodiscard]] static size_t measure_base( const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p ) noexcept
	{
		const uint8_t kind = fd.op & 0x0Fu;
		if ( kind == OP_UNIT )
			return 0;
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( kind == OP_NESTED )
				return measure_type( *td.subs[fd.sub_idx].td, p );
		if constexpr ( ( F & FEAT_VARUINT ) != 0 )
			if ( kind == OP_VARUINT || ( ( F & FEAT_ENUM ) != 0 && kind == OP_ENUM_VU ) )
				return varuint_bits( load_le( p, esz ), fd.param );
		if constexpr ( ( F & FEAT_VARSINT ) != 0 )
			if ( kind == OP_VARSINT || ( ( F & FEAT_ENUM ) != 0 && kind == OP_ENUM_VS ) )
				return varuint_bits( zigzag_enc_raw( load_le_s( p, esz ), esz ), fd.param );
		return fd.param;
	}

	[[nodiscard]] static size_t measure_field( const type_desc& td, const field_desc& fd, const uint8_t* p, bool masked ) noexcept
	{
		const uint8_t flags = fd.op & 0xF0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( flags & FL_OPTIONAL ) != 0 )
			{
				size_t b = masked ? 0u : 1u;
				if ( p[optional_flag_offset( td, fd )] != 0 )
				{
					field_desc inner = fd;
					inner.op = static_cast<uint8_t>( inner.op & ~FL_OPTIONAL );
					b += measure_field( td, inner, p, false );
				}
				return b;
			}
		size_t esz = 0, ealign = 1;
		elem_layout( td, fd, esz, ealign );
		if constexpr ( HasArray )
			if ( ( flags & ( FL_FIXED | FL_BOUNDED ) ) != 0 )
			{
				const bool bounded = ( flags & FL_BOUNDED ) != 0;
				const size_t n = bounded ? get_seq_count( p, seq_count_offset( esz, fd.bound ), fd.bound ) : fd.bound;
				size_t b = bounded ? ( masked ? ceil_log2_u32( fd.bound )
				                              : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u ) )
				                   : 0u;
				for ( size_t i = 0; i < n; ++i )
					b += measure_base( td, fd, esz, p + i * esz );
				return b;
			}
		return measure_base( td, fd, esz, p );
	}

	static void compute_msg_modes( const type_desc& td, const uint8_t* obj, size_t& full_b, size_t& mask_b, uint64_t& mask ) noexcept
	{
		full_b = 1;
		mask_b = 1u + td.meta_bits;
		mask = 0;
		uint8_t midx = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
		{
			const field_desc& fd = td.fields[i];
			const uint8_t* p = obj + fd.offset;
			full_b += measure_field( td, fd, p, false );
			if ( ( fd.op & FL_MASKABLE ) != 0 )
			{
				if ( !is_zero_field( td, fd, p ) )
				{
					mask |= uint64_t{ 1 } << midx;
					mask_b += measure_field( td, fd, p, true );
				}
				++midx;
			}
			else
			{
				mask_b += measure_field( td, fd, p, false );
			}
		}
	}

	[[gnu::noinline]] [[nodiscard]] static size_t measure_type( const type_desc& td, const uint8_t* obj ) noexcept
	{
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.kind == TK_UNION )
			{
				const uint8_t act = obj[td.tag_offset];
				return act >= td.count ? td.meta_bits : td.meta_bits + measure_field( td, td.fields[act], obj, false );
			}
		if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
			if ( td.kind == TK_MESSAGE && td.meta_bits > 0 )
			{
				size_t fb = 0, mb = 0;
				uint64_t mask = 0;
				compute_msg_modes( td, obj, fb, mb, mask );
				return mb < fb ? mb : fb;
			}
		size_t b = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
			b += measure_field( td, td.fields[i], obj + td.fields[i].offset, false );
		return b;
	}

	[[nodiscard]] static error write_base( bit_writer& w, const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p ) noexcept
	{
		const uint8_t kind = fd.op & 0x0Fu;
		switch ( kind )
		{
			case OP_UNIT: return ok_sentinel();
			case OP_BOOL: return unwrap_err( w.write_bool( p[0] != 0 ) );
			case OP_UBITS: {
				const uint64_t v = load_le( p, esz );
				if ( fd.param < 64 && ( v >> fd.param ) != 0 )
					return error::OUT_OF_RANGE;
				return write_u( w, v, fd.param ) ? ok_sentinel() : error::BUFFER_TOO_SMALL;
			}
			case OP_SBITS:
				if constexpr ( ( F & FEAT_SBITS ) != 0 )
				{
					const int64_t v = load_le_s( p, esz );
					if ( fd.param < 64 )
					{
						const int64_t half = int64_t{ 1 } << ( fd.param - 1u );
						if ( v < -half || v >= half )
							return error::OUT_OF_RANGE;
					}
					return write_u( w, static_cast<uint64_t>( v ), fd.param ) ? ok_sentinel() : error::BUFFER_TOO_SMALL;
				}
				break;
			case OP_VARUINT:
			case OP_VARSINT:
			case OP_ENUM_VU:
			case OP_ENUM_VS:
				if constexpr ( ( F & ( FEAT_VARUINT | FEAT_VARSINT ) ) != 0 )
				{
					const bool is_enum = ( kind == OP_ENUM_VU || kind == OP_ENUM_VS );
					const bool is_signed = ( kind == OP_VARSINT || kind == OP_ENUM_VS );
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
					const uint8_t max_b = fd.param;
					if ( max_b < 8 && v >= ( uint64_t{ 1 } << ( 8u * max_b ) ) )
						return error::OUT_OF_RANGE;
					uint8_t k = 0;
					while ( static_cast<uint8_t>( k + 1u ) < max_b && v >= ( uint64_t{ 1 } << ( 8u * ( k + 1u ) ) ) )
						++k;
					if ( k > 0 && !w.write_bits32( ( 1u << k ) - 1u, k ) )
						return error::BUFFER_TOO_SMALL;
					if ( static_cast<uint8_t>( k + 1u ) < max_b && !w.write_bits32( 0u, 1 ) )
						return error::BUFFER_TOO_SMALL;
					return write_u( w, v, static_cast<uint8_t>( 8u * ( k + 1u ) ) ) ? ok_sentinel()
					                                                                : error::BUFFER_TOO_SMALL;
				}
				break;
			case OP_UNORM:
				if constexpr ( ( F & FEAT_UNORM ) != 0 )
					return unwrap_err( w.write_unorm( std::bit_cast<float>( static_cast<uint32_t>( load_le( p, 4 ) ) ), fd.param ) );
				break;
			case OP_SNORM:
				if constexpr ( ( F & FEAT_SNORM ) != 0 )
					return unwrap_err( w.write_snorm( std::bit_cast<float>( static_cast<uint32_t>( load_le( p, 4 ) ) ), fd.param ) );
				break;
			case OP_F16:
			case OP_F32:
			case OP_F64:
				if constexpr ( ( F & ( FEAT_F16 | FEAT_F32 | FEAT_F64 ) ) != 0 )
					return write_u( w, load_le( p, esz ), fd.param ) ? ok_sentinel() : error::BUFFER_TOO_SMALL;
				break;
			case OP_ENUM:
			case OP_ENUM_S:
				if constexpr ( ( F & FEAT_ENUM ) != 0 )
				{
					const uint64_t raw = ( ( F & FEAT_SBITS ) != 0 && kind == OP_ENUM_S )
					                       ? static_cast<uint64_t>( load_le_s( p, esz ) )
					                       : load_le( p, esz );
					if ( !td.subs[fd.sub_idx].fn( raw ) )
						return error::OUT_OF_RANGE;
					return write_u( w, raw, fd.param ) ? ok_sentinel() : error::BUFFER_TOO_SMALL;
				}
				break;
			case OP_NESTED:
				if constexpr ( ( F & FEAT_NESTED ) != 0 )
					return write_type( w, *td.subs[fd.sub_idx].td, p );
				break;
		}
		return ok_sentinel();
	}

	[[nodiscard]] static error write_field( bit_writer& w, const type_desc& td, const field_desc& fd, const uint8_t* p, bool masked ) noexcept
	{
		const uint8_t flags = fd.op & 0xF0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( flags & FL_OPTIONAL ) != 0 )
			{
				const bool present = p[optional_flag_offset( td, fd )] != 0;
				if ( !masked && !w.write_bits32( present ? 1u : 0u, 1 ) )
					return error::BUFFER_TOO_SMALL;
				if ( !present )
					return ok_sentinel();
				field_desc inner = fd;
				inner.op = static_cast<uint8_t>( inner.op & ~FL_OPTIONAL );
				return write_field( w, td, inner, p, false );
			}
		size_t esz = 0, ealign = 1;
		elem_layout( td, fd, esz, ealign );
		if constexpr ( HasArray )
			if ( ( flags & ( FL_FIXED | FL_BOUNDED ) ) != 0 )
			{
				size_t n = fd.bound;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( ( flags & FL_BOUNDED ) != 0 )
					{
						n = get_seq_count( p, seq_count_offset( esz, fd.bound ), fd.bound );
						if ( ( masked && n == 0 ) || n > fd.bound )
							return error::OUT_OF_RANGE;
						const uint8_t lb =
						  masked ? ceil_log2_u32( fd.bound ) : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
						if ( lb > 0 && !w.write_bits32( static_cast<uint32_t>( masked ? n - 1u : n ), lb ) )
							return error::BUFFER_TOO_SMALL;
					}
				for ( size_t i = 0; i < n; ++i )
				{
					const error err = write_base( w, td, fd, esz, p + i * esz );
					if ( !is_ok( err ) )
						return err;
				}
				return ok_sentinel();
			}
		return write_base( w, td, fd, esz, p );
	}

	[[gnu::noinline]] [[nodiscard]] static error write_type( bit_writer& w, const type_desc& td, const uint8_t* obj ) noexcept
	{
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.kind == TK_UNION )
			{
				const uint8_t act = obj[td.tag_offset];
				if ( act >= td.count )
					return error::OUT_OF_RANGE;
				if ( td.meta_bits > 0 && !w.write_bits32( act, td.meta_bits ) )
					return error::BUFFER_TOO_SMALL;
				return write_field( w, td, td.fields[act], obj, false );
			}
		bool use_masked = false;
		uint64_t mask = ~uint64_t{ 0 };
		if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
			if ( td.kind == TK_MESSAGE && td.meta_bits > 0 )
			{
				size_t fb = 0, mb = 0;
				compute_msg_modes( td, obj, fb, mb, mask );
				use_masked = mb < fb;
				if ( !w.write_bits32( use_masked ? 1u : 0u, 1 ) )
					return error::BUFFER_TOO_SMALL;
				if ( use_masked && !write_u( w, mask, td.meta_bits ) )
					return error::BUFFER_TOO_SMALL;
			}
		uint8_t midx = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
		{
			const field_desc& fd = td.fields[i];
			const bool maskable = ( fd.op & FL_MASKABLE ) != 0;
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

	[[nodiscard]] static error read_base( bit_reader& r, const type_desc& td, const field_desc& fd, size_t esz, uint8_t* p ) noexcept
	{
		const uint8_t kind = fd.op & 0x0Fu;
		switch ( kind )
		{
			case OP_UNIT: return ok_sentinel();
			case OP_BOOL: {
				const auto v = r.read_bits32( 1 );
				if ( !v )
					return v.error();
				p[0] = static_cast<uint8_t>( *v );
				return ok_sentinel();
			}
			case OP_UBITS:
			case OP_F16:
			case OP_F32:
			case OP_F64: {
				const auto v = read_u( r, fd.param );
				if ( !v )
					return v.error();
				store_le( p, esz, *v );
				return ok_sentinel();
			}
			case OP_SBITS:
				if constexpr ( ( F & FEAT_SBITS ) != 0 )
				{
					const auto v = read_u( r, fd.param );
					if ( !v )
						return v.error();
					uint64_t raw = *v;
					if ( fd.param < 64 && ( raw & ( uint64_t{ 1 } << ( fd.param - 1u ) ) ) != 0 )
						raw |= ~( ( uint64_t{ 1 } << fd.param ) - 1u );
					store_le( p, esz, raw );
					return ok_sentinel();
				}
				break;
			case OP_VARUINT:
			case OP_VARSINT:
			case OP_ENUM_VU:
			case OP_ENUM_VS:
				if constexpr ( ( F & ( FEAT_VARUINT | FEAT_VARSINT ) ) != 0 )
				{
					const uint8_t max_b = fd.param;
					uint8_t k = 0;
					while ( static_cast<uint8_t>( k + 1u ) < max_b )
					{
						const auto bit = r.read_bits32( 1 );
						if ( !bit )
							return bit.error();
						if ( *bit == 0 )
							break;
						++k;
					}
					const auto val = read_u( r, static_cast<uint8_t>( 8u * ( k + 1u ) ) );
					if ( !val )
						return val.error();
					uint64_t u = *val;
					if ( k > 0 && u < ( uint64_t{ 1 } << ( 8u * k ) ) )
						return error::INVALID_VARINT;
					if constexpr ( ( F & FEAT_VARSINT ) != 0 )
						if ( kind == OP_VARSINT || kind == OP_ENUM_VS )
							u = ( u >> 1 ) ^ ( ~( u & 1u ) + 1u );
					if constexpr ( ( F & FEAT_ENUM ) != 0 )
						if ( ( kind == OP_ENUM_VU || kind == OP_ENUM_VS ) && !td.subs[fd.sub_idx].fn( u ) )
							return error::INVALID_ENUM;
					store_le( p, esz, u );
					return ok_sentinel();
				}
				break;
			case OP_UNORM:
				if constexpr ( ( F & FEAT_UNORM ) != 0 )
				{
					const auto f = r.read_unorm( fd.param );
					if ( !f )
						return f.error();
					store_le( p, 4, std::bit_cast<uint32_t>( *f ) );
					return ok_sentinel();
				}
				break;
			case OP_SNORM:
				if constexpr ( ( F & FEAT_SNORM ) != 0 )
				{
					const auto f = r.read_snorm( fd.param );
					if ( !f )
						return f.error();
					store_le( p, 4, std::bit_cast<uint32_t>( *f ) );
					return ok_sentinel();
				}
				break;
			case OP_ENUM:
			case OP_ENUM_S:
				if constexpr ( ( F & FEAT_ENUM ) != 0 )
				{
					const auto v = read_u( r, fd.param );
					if ( !v )
						return v.error();
					uint64_t raw = *v;
					if constexpr ( ( F & FEAT_SBITS ) != 0 )
						if ( kind == OP_ENUM_S && fd.param < 64 &&
						     ( raw & ( uint64_t{ 1 } << ( fd.param - 1u ) ) ) != 0 )
							raw |= ~( ( uint64_t{ 1 } << fd.param ) - 1u );
					if ( !td.subs[fd.sub_idx].fn( raw ) )
						return error::INVALID_ENUM;
					store_le( p, esz, raw );
					return ok_sentinel();
				}
				break;
			case OP_NESTED:
				if constexpr ( ( F & FEAT_NESTED ) != 0 )
					return read_type( r, *td.subs[fd.sub_idx].td, p );
				break;
		}
		return ok_sentinel();
	}

	[[nodiscard]] static error read_field( bit_reader& r, const type_desc& td, const field_desc& fd, uint8_t* p, bool masked ) noexcept
	{
		const uint8_t flags = fd.op & 0xF0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( flags & FL_OPTIONAL ) != 0 )
			{
				const size_t flag_off = optional_flag_offset( td, fd );
				bool present = true;
				if ( !masked )
				{
					const auto b = r.read_bits32( 1 );
					if ( !b )
						return b.error();
					present = ( *b != 0 );
				}
				p[flag_off] = present ? 1u : 0u;
				if ( !present )
					return ok_sentinel();
				field_desc inner = fd;
				inner.op = static_cast<uint8_t>( inner.op & ~FL_OPTIONAL );
				return read_field( r, td, inner, p, false );
			}
		size_t esz = 0, ealign = 1;
		elem_layout( td, fd, esz, ealign );
		if constexpr ( HasArray )
			if ( ( flags & ( FL_FIXED | FL_BOUNDED ) ) != 0 )
			{
				uint32_t n = fd.bound;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( ( flags & FL_BOUNDED ) != 0 )
					{
						const uint8_t lb =
						  masked ? ceil_log2_u32( fd.bound ) : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
						n = 0;
						if ( lb > 0 )
						{
							const auto raw = r.read_bits32( lb );
							if ( !raw )
								return raw.error();
							n = *raw;
						}
						if ( masked )
							++n;
						if ( n > fd.bound )
							return error::INVALID_LENGTH;
						set_seq_count( p, seq_count_offset( esz, fd.bound ), fd.bound, n );
					}
				for ( uint32_t i = 0; i < n; ++i )
				{
					const error err = read_base( r, td, fd, esz, p + i * esz );
					if ( !is_ok( err ) )
						return err;
				}
				return ok_sentinel();
			}
		return read_base( r, td, fd, esz, p );
	}

	[[gnu::noinline]] [[nodiscard]] static error read_type( bit_reader& r, const type_desc& td, uint8_t* obj ) noexcept
	{
		std::memset( obj, 0, td.sizeof_t );
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.kind == TK_UNION )
			{
				uint32_t idx = 0;
				if ( td.meta_bits > 0 )
				{
					const auto raw = r.read_bits32( td.meta_bits );
					if ( !raw )
						return raw.error();
					idx = *raw;
				}
				if ( idx >= td.count )
					return error::INVALID_TAG;
				obj[td.tag_offset] = static_cast<uint8_t>( idx );
				return read_field( r, td, td.fields[idx], obj, false );
			}
		bool masked_mode = false;
		uint64_t mask = ~uint64_t{ 0 };
		if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
			if ( td.kind == TK_MESSAGE && td.meta_bits > 0 )
			{
				const auto m = r.read_bits32( 1 );
				if ( !m )
					return m.error();
				masked_mode = ( *m != 0 );
				if ( masked_mode )
				{
					const auto mk = read_u( r, td.meta_bits );
					if ( !mk )
						return mk.error();
					mask = *mk;
				}
			}
		uint8_t midx = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
		{
			const field_desc& fd = td.fields[i];
			const bool maskable = ( fd.op & FL_MASKABLE ) != 0;
			bool present = true;
			if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
				if ( maskable )
				{
					present = !masked_mode || ( ( ( mask >> midx ) & 1u ) != 0 );
					++midx;
				}
			if ( !present )
				continue;
			const error err = read_field( r, td, fd, obj + fd.offset, masked_mode && maskable );
			if ( !is_ok( err ) )
				return err;
		}
		return ok_sentinel();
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
	bit_writer w( out );
	const error err =
	  detail::engine<traits<T>::features>::write_type( w, traits<T>::desc, reinterpret_cast<const uint8_t*>( &msg ) );
	if ( !detail::is_ok( err ) )
		return std::unexpected( err );
	return w.finish();
}

/// Decodes `in` into `msg` and returns the number of bytes consumed (or a `bistro::error`).
template <typename T>
[[nodiscard]] std::expected<size_t, error> decode( std::span<const uint8_t> in, T& msg ) noexcept
{
	bit_reader r( in );
	const error err =
	  detail::engine<traits<T>::features>::read_type( r, traits<T>::desc, reinterpret_cast<uint8_t*>( &msg ) );
	if ( !detail::is_ok( err ) )
		return std::unexpected( err );
	return r.finish();
}

} // namespace bistro
