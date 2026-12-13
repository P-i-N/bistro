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

/// 6-byte ROM descriptor for one struct/message field or union variant.
/// Note: `bytes[N]` / `bytes[..Max]` use `OP_UBITS | FL_FIXED` / `FL_BOUNDED` (`param = 8`, `esz = 1`).
struct field_desc
{
	uint8_t op;          // op_kind | FL_*
	uint8_t param;       // bit width W (1..64) or varint max_bytes (2, 4, 8)
	uint8_t sub_idx;     // index into type_desc::subs
	uint8_t bound;       // N for fixed_array / bytes[N], Max for bounded_array / bytes[..Max] (1..254)
	uint16_t offset_esz; // bits 0..11: byte offset (0..4095); bits 12..15: scalar element byte size (0,1,2,4,8)

	[[nodiscard]] constexpr uint16_t offset() const noexcept { return static_cast<uint16_t>( offset_esz & 0x0FFFu ); }
	[[nodiscard]] constexpr uint8_t esz_hint() const noexcept { return static_cast<uint8_t>( offset_esz >> 12u ); }
};

static_assert( sizeof( field_desc ) == 6, "bistro: field_desc must pack into 6 bytes" );

[[nodiscard]] constexpr uint16_t pack_offset_esz( size_t offset, uint8_t esz ) noexcept
{
	return static_cast<uint16_t>( ( offset & 0x0FFFu ) | ( static_cast<size_t>( esz ) << 12u ) );
}

/// Compact ROM descriptor for a `struct`, `message`, or `union`.
struct type_desc
{
	uint8_t kind;         // TK_STRUCT / TK_MESSAGE / TK_UNION
	uint8_t meta_bits;    // mask_bits (0..32) or tag_bits (0..8)
	uint8_t count;        // field count (0..32) or variant count (1..255)
	uint8_t max_bytes;    // max wire bytes (0..254)
	uint16_t size_flags;  // bits 0..11: sizeof(T) (0..4095); bit 12: can_be_zero; bits 13..15: log2(alignof(T))
	uint16_t tag_or_zero; // union: Tag byte offset; struct/message: exact zero_bits (0..2032)
	const field_desc* fields;
	const sub_ref* subs;

	[[nodiscard]] constexpr uint16_t sizeof_t() const noexcept { return static_cast<uint16_t>( size_flags & 0x0FFFu ); }
	[[nodiscard]] constexpr bool can_be_zero() const noexcept { return ( size_flags & 0x1000u ) != 0; }
	[[nodiscard]] constexpr size_t align_t() const noexcept { return size_t{ 1 } << ( size_flags >> 13u ); }
};

[[nodiscard]] constexpr uint16_t pack_size_flags( size_t sz, size_t align_t, bool can_be_zero ) noexcept
{
	const auto log2_a = static_cast<unsigned>( std::bit_width( align_t ) - 1 );
	return static_cast<uint16_t>( ( sz & 0x0FFFu ) | ( can_be_zero ? 0x1000u : 0u ) | ( log2_a << 13u ) );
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
	return ( ( fd.op & 0x0Fu ) == OP_NESTED ) ? td.subs[fd.sub_idx].td->sizeof_t() : fd.esz_hint();
}

[[nodiscard]] inline size_t elem_align( const type_desc& td, const field_desc& fd ) noexcept
{
	const uint8_t kind = fd.op & 0x0Fu;
	if ( kind == OP_NESTED )
		return td.subs[fd.sub_idx].td->align_t();
	if ( kind == OP_F64 )
		return alignof( double );
	switch ( fd.esz_hint() )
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
	const uint8_t flags = fd.op & 0xF0u;
	if ( ( flags & FL_FIXED ) != 0 )
		return esz * fd.bound;
	if ( ( flags & FL_BOUNDED ) != 0 )
	{
		const size_t ealign = elem_align( td, fd );
		return ( esz * fd.bound + 1u + ealign - 1u ) & ~( ealign - 1u );
	}
	return esz;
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

	[[nodiscard]] uint8_t read_varuint_k( uint8_t max_bytes ) noexcept
	{
		const auto max_p = static_cast<uint8_t>( max_bytes - 1u );
		if ( acc_bits < max_p && pos < cap )
		{
			acc |= static_cast<uint32_t>( in[pos++] ) << acc_bits;
			acc_bits = static_cast<uint8_t>( acc_bits + 8u );
		}
		const uint32_t low = acc & ( ( uint32_t{ 1 } << max_p ) - 1u );
		const auto k = static_cast<uint8_t>( std::countr_one( low ) );
		const auto consume = static_cast<uint8_t>( ( k < max_p ) ? ( k + 1u ) : max_p );
		if ( acc_bits < consume )
		{
			eof = true;
			acc = 0;
			acc_bits = 0;
			return 0u;
		}
		acc >>= consume;
		acc_bits = static_cast<uint8_t>( acc_bits - consume );
		return k;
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
[[nodiscard]] constexpr error unwrap_err( const std::expected<void, error>& r ) noexcept
{
	return r ? ok_sentinel() : r.error();
}

template <uint32_t F>
struct engine
{
	static constexpr bool Has64 = ( F & FEAT_BITS64 ) != 0;
	static constexpr bool HasArray = ( F & ( FEAT_FIXED | FEAT_BOUNDED ) ) != 0;

	[[nodiscard]] static size_t elem_sz( const type_desc& td, const field_desc& fd ) noexcept
	{
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( ( fd.op & 0x0Fu ) == OP_NESTED )
				return td.subs[fd.sub_idx].td->sizeof_t();
		static_cast<void>( td );
		return fd.esz_hint();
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
		const uint8_t kind = fd.op & 0x0Fu;
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( kind == OP_NESTED )
				return is_zero_type( *td.subs[fd.sub_idx].td, p );
		if constexpr ( ( F & FEAT_UNORM ) != 0 )
			if ( kind == OP_UNORM )
			{
				const auto b = static_cast<uint32_t>( load_le( p, 4 ) );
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
		const size_t esz = elem_sz( td, fd );
		if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
			if ( ( flags & FL_BOUNDED ) != 0 )
				return p[esz * fd.bound] == 0;
		if constexpr ( ( F & FEAT_FIXED ) != 0 )
			if ( ( flags & FL_FIXED ) != 0 )
			{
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
			if ( td.kind == TK_UNION )
				return false;
		for ( uint8_t i = 0; i < td.count; ++i )
			if ( !is_zero_field( td, td.fields[i], obj + td.fields[i].offset() ) )
				return false;
		return true;
	}

	/// `O(1)` Mode `0` zero-representation bit size of a maskable field `fd`.
	[[nodiscard]] static size_t field_zero_bits( const type_desc& td, const field_desc& fd ) noexcept
	{
		const uint8_t flags = fd.op & 0xF0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( flags & FL_OPTIONAL ) != 0 )
				return 1u;
		if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
			if ( ( flags & FL_BOUNDED ) != 0 )
				return ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
		size_t base_z = fd.param;
		const uint8_t kind = fd.op & 0x0Fu;
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( kind == OP_NESTED )
				base_z = td.subs[fd.sub_idx].td->tag_or_zero;
		if constexpr ( ( F & ( FEAT_VARUINT | FEAT_VARSINT ) ) != 0 )
			if ( kind == OP_VARUINT || kind == OP_VARSINT || kind == OP_ENUM_VU || kind == OP_ENUM_VS )
				base_z = 9u;
		if constexpr ( ( F & FEAT_FIXED ) != 0 )
			if ( ( flags & FL_FIXED ) != 0 )
				return base_z * fd.bound;
		return base_z;
	}

	/// Selects Mode `0` vs Mode `1` in `O(count)` using a native 32-bit presence mask (`M <= 32`).
	static void select_msg_mode( const type_desc& td, const uint8_t* obj, bool& use_masked, uint32_t& mask ) noexcept
	{
		mask = 0;
		size_t saved = 0;
		uint8_t midx = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
		{
			const field_desc& fd = td.fields[i];
			if ( ( fd.op & FL_MASKABLE ) == 0 )
				continue;
			if ( is_zero_field( td, fd, obj + fd.offset() ) )
			{
				saved += field_zero_bits( td, fd );
			}
			else
			{
				mask |= uint32_t{ 1 } << midx;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( ( fd.op & FL_BOUNDED ) != 0 && std::has_single_bit( fd.bound ) )
						++saved;
			}
			++midx;
		}
		use_masked = ( td.meta_bits == 1u ) ? ( mask == 0u ) : ( saved > td.meta_bits );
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
				size_t b = 1u;
				if ( p[optional_flag_offset( td, fd )] != 0 )
				{
					field_desc inner = fd;
					inner.op = static_cast<uint8_t>( inner.op & ~FL_OPTIONAL );
					b += measure_field( td, inner, p, false );
				}
				return b;
			}
		const size_t esz = elem_sz( td, fd );
		if constexpr ( HasArray )
			if ( ( flags & ( FL_FIXED | FL_BOUNDED ) ) != 0 )
			{
				const bool bounded = ( flags & FL_BOUNDED ) != 0;
				const size_t n = bounded ? p[esz * fd.bound] : fd.bound;
				size_t b = bounded ? ( masked ? ceil_log2_u32( fd.bound )
				                              : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u ) )
				                   : 0u;
				for ( size_t i = 0; i < n; ++i )
					b += measure_base( td, fd, esz, p + i * esz );
				return b;
			}
		return measure_base( td, fd, esz, p );
	}

	BISTRO_SIZE_NOINLINE [[nodiscard]] static size_t measure_type( const type_desc& td, const uint8_t* obj ) noexcept
	{
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.kind == TK_UNION )
			{
				const uint8_t act = obj[td.tag_or_zero];
				return act >= td.count ? td.meta_bits : td.meta_bits + measure_field( td, td.fields[act], obj, false );
			}
		if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
			if ( td.kind == TK_MESSAGE && td.meta_bits > 0 )
			{
				bool use_masked = false;
				uint32_t mask = 0;
				select_msg_mode( td, obj, use_masked, mask );
				size_t b = 1u + ( ( use_masked && td.meta_bits > 1u ) ? td.meta_bits : 0u );
				uint8_t midx = 0;
				for ( uint8_t i = 0; i < td.count; ++i )
				{
					const field_desc& fd = td.fields[i];
					const bool maskable = ( fd.op & FL_MASKABLE ) != 0;
					bool present = true;
					if ( maskable )
					{
						present = !use_masked || ( ( ( mask >> midx ) & 1u ) != 0 );
						++midx;
					}
					if ( present )
						b += measure_field( td, fd, obj + fd.offset(), use_masked && maskable );
				}
				return b;
			}
		size_t b = 0;
		for ( uint8_t i = 0; i < td.count; ++i )
			b += measure_field( td, td.fields[i], obj + td.fields[i].offset(), false );
		return b;
	}

	[[nodiscard]] static error write_base( fast_writer& w, const type_desc& td, const field_desc& fd, size_t esz, const uint8_t* p ) noexcept
	{
		const uint8_t kind = fd.op & 0x0Fu;
		switch ( kind )
		{
			case OP_UNIT: return ok_sentinel();
			case OP_BOOL:
				w.write_bits32( p[0] != 0 ? 1u : 0u, 1u );
				return ok_sentinel();
			case OP_UBITS: {
				const uint64_t v = load_le( p, esz );
				if ( fd.param < 64 && ( v >> fd.param ) != 0 )
					return error::OUT_OF_RANGE;
				write_u( w, v, fd.param );
				return ok_sentinel();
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
					write_u( w, static_cast<uint64_t>( v ), fd.param );
					return ok_sentinel();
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
					if ( fd.param < 8u && ( v >> ( 8u * fd.param ) ) != 0 )
						return error::OUT_OF_RANGE;
					const uint8_t k = varuint_k( v );
					const auto pbits = static_cast<uint8_t>( ( k + 1u < fd.param ) ? ( k + 1u ) : ( fd.param - 1u ) );
					w.write_bits32( ( 1u << k ) - 1u, pbits );
					write_u( w, v, static_cast<uint8_t>( 8u * ( k + 1u ) ) );
					return ok_sentinel();
				}
				break;
			case OP_UNORM:
				if constexpr ( ( F & FEAT_UNORM ) != 0 )
				{
					auto bits = static_cast<uint32_t>( load_le( p, 4 ) );
					if ( bits == 0x80000000u )
						bits = 0;
					const int32_t q = quantize_unorm_u( bits, fd.param );
					if ( q < 0 )
						return error::OUT_OF_RANGE;
					w.write_bits32( static_cast<uint32_t>( q ), fd.param );
					return ok_sentinel();
				}
				break;
			case OP_SNORM:
				if constexpr ( ( F & FEAT_SNORM ) != 0 )
				{
					const auto bits = static_cast<uint32_t>( load_le( p, 4 ) );
					int32_t q = quantize_unorm_u( bits & 0x7FFFFFFFu, static_cast<uint8_t>( fd.param - 1u ) );
					if ( q < 0 )
						return error::OUT_OF_RANGE;
					if ( ( bits >> 31u ) != 0 )
						q = -q;
					w.write_bits32( static_cast<uint32_t>( q ), fd.param );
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
					const uint64_t raw = ( ( F & FEAT_SBITS ) != 0 && kind == OP_ENUM_S )
					                       ? static_cast<uint64_t>( load_le_s( p, esz ) )
					                       : load_le( p, esz );
					if ( !td.subs[fd.sub_idx].fn( raw ) )
						return error::OUT_OF_RANGE;
					write_u( w, raw, fd.param );
					return ok_sentinel();
				}
				break;
			case OP_NESTED:
				if constexpr ( ( F & FEAT_NESTED ) != 0 )
					return write_type( w, *td.subs[fd.sub_idx].td, p );
				break;
		}
		return ok_sentinel();
	}

	[[nodiscard]] static error write_field( fast_writer& w, const type_desc& td, const field_desc& fd, const uint8_t* p, bool masked ) noexcept
	{
		const uint8_t flags = fd.op & 0xF0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( flags & FL_OPTIONAL ) != 0 )
			{
				const bool present = p[optional_flag_offset( td, fd )] != 0;
				w.write_bits32( present ? 1u : 0u, 1u );
				if ( !present )
					return ok_sentinel();
				field_desc inner = fd;
				inner.op = static_cast<uint8_t>( inner.op & ~FL_OPTIONAL );
				return write_field( w, td, inner, p, false );
			}
		const size_t esz = elem_sz( td, fd );
		if constexpr ( HasArray )
			if ( ( flags & ( FL_FIXED | FL_BOUNDED ) ) != 0 )
			{
				size_t n = fd.bound;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( ( flags & FL_BOUNDED ) != 0 )
					{
						n = p[esz * fd.bound];
						if ( ( masked && n == 0 ) || n > fd.bound )
							return error::OUT_OF_RANGE;
						const uint8_t lb =
						  masked ? ceil_log2_u32( fd.bound ) : ceil_log2_u32( static_cast<uint32_t>( fd.bound ) + 1u );
						if ( lb > 0 )
							w.write_bits32( static_cast<uint32_t>( masked ? n - 1u : n ), lb );
					}
				if ( ( fd.op & 0x0Fu ) == OP_UBITS && fd.param == 8u )
				{
					w.write_bytes( p, n );
					return ok_sentinel();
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

	BISTRO_SIZE_NOINLINE [[nodiscard]] static error write_type( fast_writer& w, const type_desc& td, const uint8_t* obj ) noexcept
	{
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.kind == TK_UNION )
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
			if ( td.kind == TK_MESSAGE && td.meta_bits > 0 )
			{
				select_msg_mode( td, obj, use_masked, mask );
				w.write_bits32( use_masked ? 1u : 0u, 1u );
				if ( use_masked && td.meta_bits > 1u )
					w.write_bits32( mask, td.meta_bits );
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
			const error err = write_field( w, td, fd, obj + fd.offset(), use_masked && maskable );
			if ( !is_ok( err ) )
				return err;
		}
		return ok_sentinel();
	}

	static void zero_field( const type_desc& td, const field_desc& fd, uint8_t* p ) noexcept
	{
		const uint8_t flags = fd.op & 0xF0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( flags & FL_OPTIONAL ) != 0 )
			{
				p[optional_flag_offset( td, fd )] = 0;
				return;
			}
		const size_t esz = elem_sz( td, fd );
		if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
			if ( ( flags & FL_BOUNDED ) != 0 )
			{
				p[esz * fd.bound] = 0;
				return;
			}
		size_t n = 1u;
		if constexpr ( ( F & FEAT_FIXED ) != 0 )
			if ( ( flags & FL_FIXED ) != 0 )
				n = fd.bound;
		if constexpr ( ( F & FEAT_NESTED ) != 0 )
			if ( ( fd.op & 0x0Fu ) == OP_NESTED )
			{
				const type_desc& sub = *td.subs[fd.sub_idx].td;
				for ( size_t i = 0; i < n; ++i )
					zero_type( sub, p + i * esz );
				return;
			}
		for ( size_t i = 0; i < n; ++i )
			store_le( p + i * esz, esz, 0 );
	}

	static void zero_type( const type_desc& td, uint8_t* obj ) noexcept
	{
		for ( uint8_t i = 0; i < td.count; ++i )
			zero_field( td, td.fields[i], obj + td.fields[i].offset() );
	}

	[[nodiscard]] static error read_base( fast_reader& r, const type_desc& td, const field_desc& fd, size_t esz, uint8_t* p ) noexcept
	{
		const uint8_t kind = fd.op & 0x0Fu;
		switch ( kind )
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
			case OP_VARUINT:
			case OP_VARSINT:
			case OP_ENUM_VU:
			case OP_ENUM_VS:
				if constexpr ( ( F & ( FEAT_VARUINT | FEAT_VARSINT ) ) != 0 )
				{
					const uint8_t k = r.read_varuint_k( fd.param );
					uint64_t u = read_u( r, static_cast<uint8_t>( 8u * ( k + 1u ) ) );
					if constexpr ( !Has64 )
					{
						if ( k > 0u && static_cast<uint32_t>( u ) < ( uint32_t{ 1 } << ( 8u * k ) ) )
							return error::INVALID_VARINT;
					}
					else
					{
						if ( k > 0u && u < ( uint64_t{ 1 } << ( 8u * k ) ) )
							return error::INVALID_VARINT;
					}
					if constexpr ( ( F & FEAT_VARSINT ) != 0 )
						if ( kind == OP_VARSINT || kind == OP_ENUM_VS )
							u = zigzag_dec_raw( u );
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
					const uint32_t raw = r.read_bits32( fd.param );
					const uint32_t m = ( uint32_t{ 1 } << fd.param ) - 1u;
					const float f = static_cast<float>( raw ) / static_cast<float>( m );
					store_le( p, 4, std::bit_cast<uint32_t>( f ) );
					return ok_sentinel();
				}
				break;
			case OP_SNORM:
				if constexpr ( ( F & FEAT_SNORM ) != 0 )
				{
					uint32_t raw = r.read_bits32( fd.param );
					if ( ( raw & ( uint32_t{ 1 } << ( fd.param - 1u ) ) ) != 0 )
						raw |= ~( ( uint32_t{ 1 } << fd.param ) - 1u );
					const auto q = static_cast<int32_t>( raw );
					if ( q == -( int32_t{ 1 } << ( fd.param - 1u ) ) )
						return error::OUT_OF_RANGE;
					const uint32_t m = ( uint32_t{ 1 } << ( fd.param - 1u ) ) - 1u;
					const float f = static_cast<float>( q ) / static_cast<float>( m );
					store_le( p, 4, std::bit_cast<uint32_t>( f ) );
					return ok_sentinel();
				}
				break;
			case OP_ENUM:
			case OP_ENUM_S:
				if constexpr ( ( F & FEAT_ENUM ) != 0 )
				{
					uint64_t raw = read_u( r, fd.param );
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

	[[nodiscard]] static error read_field( fast_reader& r, const type_desc& td, const field_desc& fd, uint8_t* p, bool masked ) noexcept
	{
		const uint8_t flags = fd.op & 0xF0u;
		if constexpr ( ( F & FEAT_OPTIONAL ) != 0 )
			if ( ( flags & FL_OPTIONAL ) != 0 )
			{
				const size_t flag_off = optional_flag_offset( td, fd );
				const bool present = ( r.read_bits32( 1u ) != 0u );
				if ( r.eof )
					return error::UNEXPECTED_EOF;
				p[flag_off] = present ? 1u : 0u;
				if ( !present )
					return ok_sentinel();
				field_desc inner = fd;
				inner.op = static_cast<uint8_t>( inner.op & ~FL_OPTIONAL );
				return read_field( r, td, inner, p, false );
			}
		const size_t esz = elem_sz( td, fd );
		if constexpr ( HasArray )
			if ( ( flags & ( FL_FIXED | FL_BOUNDED ) ) != 0 )
			{
				uint32_t n = fd.bound;
				if constexpr ( ( F & FEAT_BOUNDED ) != 0 )
					if ( ( flags & FL_BOUNDED ) != 0 )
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
						p[esz * fd.bound] = static_cast<uint8_t>( n );
					}
				if ( ( fd.op & 0x0Fu ) == OP_UBITS && fd.param == 8u )
				{
					r.read_bytes( p, n );
					return r.eof ? error::UNEXPECTED_EOF : ok_sentinel();
				}
				for ( uint32_t i = 0; i < n; ++i )
				{
					const error err = read_base( r, td, fd, esz, p + i * esz );
					if ( r.eof )
						return error::UNEXPECTED_EOF;
					if ( !is_ok( err ) )
						return err;
				}
				return ok_sentinel();
			}
		return read_base( r, td, fd, esz, p );
	}

	BISTRO_SIZE_NOINLINE [[nodiscard]] static error read_type( fast_reader& r, const type_desc& td, uint8_t* obj ) noexcept
	{
		if constexpr ( ( F & FEAT_UNION ) != 0 )
			if ( td.kind == TK_UNION )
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
			if ( td.kind == TK_MESSAGE && td.meta_bits > 0 )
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
			const bool maskable = ( fd.op & FL_MASKABLE ) != 0;
			bool present = true;
			if constexpr ( ( F & FEAT_MSG_MASK ) != 0 )
				if ( maskable )
				{
					present = !masked_mode || ( ( ( mask >> midx ) & 1u ) != 0 );
					++midx;
				}
			if ( !present )
			{
				zero_field( td, fd, obj + fd.offset() );
				continue;
			}
			const error err = read_field( r, td, fd, obj + fd.offset(), masked_mode && maskable );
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
