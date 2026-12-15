#pragma once

#include <bit>
#include <cstring>
#include <expected>
#include <span>
#include <stddef.h>
#include <stdint.h>

#include "./base.hpp"

namespace bistro {

////////////////////////////////////////////////////////////////////////////////

/// LSB-first bitstream writer into a caller-owned byte span.
/// Uses a 32-bit accumulator for compact code on 32-bit embedded targets and pads
/// the final partial byte with zero bits in `finish()`.
struct bit_writer
{
	constexpr explicit bit_writer( std::span<uint8_t> out ) noexcept : _out( out ) {}

	[[nodiscard]] constexpr size_t bit_pos() const noexcept { return _pos * 8u + _acc_bits; }

	/// Writes the lowest `count` bits (`0..32`) of `value`, LSB-first.
	BISTRO_SIZE_NOINLINE [[nodiscard]] constexpr bool write_bits32( uint32_t value, uint8_t count ) noexcept
	{
		if ( _overflow || count > 32 )
		{
			_overflow = true;
			return false;
		}
		if ( count == 0 )
			return true;
		if ( count > 24 )
		{
			if ( !write_bits24( value & 0xFFFFFFu, 24 ) )
				return false;
			return write_bits24( value >> 24, static_cast<uint8_t>( count - 24u ) );
		}
		return write_bits24( value, count );
	}

	/// Writes the lowest `count` bits (`0..64`) of `value`, LSB-first.
	/// Returns `false` when the output span does not have enough space.
	[[nodiscard]] constexpr bool write_bits( uint64_t value, size_t count ) noexcept
	{
		if ( _overflow || count > 64 )
		{
			_overflow = true;
			return false;
		}
		if ( count <= 32 )
			return write_bits32( static_cast<uint32_t>( value ), static_cast<uint8_t>( count ) );
		if ( !write_bits32( static_cast<uint32_t>( value ), 32 ) )
			return false;
		return write_bits32( static_cast<uint32_t>( value >> 32 ), static_cast<uint8_t>( count - 32u ) );
	}

	/// Bulk-writes a contiguous byte span, using `memcpy` when byte-aligned.
	[[nodiscard]] constexpr bool write_bytes( std::span<const uint8_t> data ) noexcept
	{
		if ( _overflow )
			return false;
		if ( data.empty() )
			return true;
		const size_t avail = _out.size() - _pos;
		if ( _acc_bits == 0 )
		{
			if ( avail < data.size() )
			{
				_overflow = true;
				return false;
			}
			if consteval
			{
				for ( uint8_t b : data )
					_out[_pos++] = b;
			}
			else
			{
				std::memcpy( _out.data() + _pos, data.data(), data.size() );
				_pos += data.size();
			}
			return true;
		}
		if ( avail <= data.size() )
		{
			_overflow = true;
			return false;
		}
		for ( uint8_t b : data )
		{
			_acc |= static_cast<uint32_t>( b ) << _acc_bits;
			_out[_pos++] = static_cast<uint8_t>( _acc & 0xFFu );
			_acc >>= 8;
		}
		return true;
	}

	[[nodiscard]] constexpr std::expected<void, error> write_bool( bool value ) noexcept
	{
		if ( !write_bits32( value ? 1u : 0u, 1 ) )
			return std::unexpected( error::BUFFER_TOO_SMALL );
		return {};
	}

	[[nodiscard]] constexpr std::expected<void, error> write_ubits( uint64_t value, size_t width ) noexcept
	{
		if ( width == 0 || width > 64 || ( width < 64 && ( value >> width ) != 0 ) )
			return std::unexpected( error::OUT_OF_RANGE );
		if ( !write_bits( value, width ) )
			return std::unexpected( error::BUFFER_TOO_SMALL );
		return {};
	}

	[[nodiscard]] constexpr std::expected<void, error> write_sbits( int64_t value, size_t width ) noexcept
	{
		if ( width < 2 || width > 64 )
			return std::unexpected( error::OUT_OF_RANGE );
		if ( width < 64 )
		{
			const int64_t half = int64_t{ 1 } << ( width - 1u );
			if ( value < -half || value > half - 1 )
				return std::unexpected( error::OUT_OF_RANGE );
		}
		if ( !write_bits( static_cast<uint64_t>( value ), width ) )
			return std::unexpected( error::BUFFER_TOO_SMALL );
		return {};
	}

	[[nodiscard]] constexpr std::expected<void, error> write_varuint( uint64_t value, size_t max_bytes ) noexcept
	{
		if ( max_bytes != 2u && max_bytes != 4u && max_bytes != 8u )
			return std::unexpected( error::OUT_OF_RANGE );
		if ( max_bytes < 8u && ( value >> ( 8u * max_bytes ) ) != 0 )
			return std::unexpected( error::OUT_OF_RANGE );

		const size_t mc = detail::leb128_max_chunks( max_bytes );
		for ( size_t c = 0; c + 1u < mc; ++c )
		{
			if ( value < 0x80u )
			{
				if ( !write_bits32( static_cast<uint32_t>( value ), 8u ) )
					return std::unexpected( error::BUFFER_TOO_SMALL );
				return {};
			}
			if ( !write_bits32( static_cast<uint32_t>( ( value & 0x7Fu ) | 0x80u ), 8u ) )
				return std::unexpected( error::BUFFER_TOO_SMALL );
			value >>= 7u;
		}
		if ( !write_bits32( static_cast<uint32_t>( value ), detail::leb128_rem_bits( max_bytes ) ) )
			return std::unexpected( error::BUFFER_TOO_SMALL );
		return {};
	}

	[[nodiscard]] constexpr std::expected<void, error> write_reserved( uint8_t n ) noexcept
	{
		if ( n > 64u )
			return std::unexpected( error::OUT_OF_RANGE );
		if ( n == 0u )
			return {};
		if ( !write_bits( 0, n ) )
			return std::unexpected( error::BUFFER_TOO_SMALL );
		return {};
	}

	[[nodiscard]] constexpr std::expected<void, error> write_align( uint8_t a ) noexcept
	{
		if ( a < 2u || a > 64u || !std::has_single_bit( a ) )
			return std::unexpected( error::OUT_OF_RANGE );
		const size_t mask = static_cast<size_t>( a ) - 1u;
		const auto pad = static_cast<uint8_t>( ( a - ( bit_pos() & mask ) ) & mask );
		return write_reserved( pad );
	}

	/// Flushes any trailing partial byte with zero padding and returns bytes written.
	[[nodiscard]] constexpr std::expected<size_t, error> finish() noexcept
	{
		if ( _overflow )
			return std::unexpected( error::BUFFER_TOO_SMALL );
		if ( _acc_bits > 0 )
		{
			if ( _pos >= _out.size() )
			{
				_overflow = true;
				return std::unexpected( error::BUFFER_TOO_SMALL );
			}
			_out[_pos++] = static_cast<uint8_t>( _acc & 0xFFu );
			_acc = 0;
			_acc_bits = 0;
		}
		return _pos;
	}

private:
	constexpr bool write_bits24( uint32_t value, uint8_t count ) noexcept
	{
		const uint32_t mask = ( uint32_t{ 1 } << count ) - 1u;
		_acc |= ( value & mask ) << _acc_bits;
		_acc_bits = static_cast<uint8_t>( _acc_bits + count );
		while ( _acc_bits >= 8 )
		{
			if ( _pos >= _out.size() )
			{
				_overflow = true;
				return false;
			}
			_out[_pos++] = static_cast<uint8_t>( _acc & 0xFFu );
			_acc >>= 8;
			_acc_bits = static_cast<uint8_t>( _acc_bits - 8u );
		}
		if ( _acc_bits > 0 && _pos >= _out.size() )
		{
			_overflow = true;
			return false;
		}
		return true;
	}

	std::span<uint8_t> _out;
	size_t _pos = 0;
	uint32_t _acc = 0;
	uint8_t _acc_bits = 0;
	bool _overflow = false;
};

////////////////////////////////////////////////////////////////////////////////

/// LSB-first bitstream reader from a caller-owned byte span.
/// Uses a 32-bit bit accumulator and validates zero end-padding bits in `finish()`.
struct bit_reader
{
	constexpr explicit bit_reader( std::span<const uint8_t> in ) noexcept : _in( in ) {}

	[[nodiscard]] constexpr size_t bit_pos() const noexcept { return _byte_pos * 8u - _acc_bits; }

	/// Reads `count` bits (`0..32`), LSB-first.
	BISTRO_SIZE_NOINLINE [[nodiscard]] constexpr std::expected<uint32_t, error> read_bits32( uint8_t count ) noexcept
	{
		if ( count == 0 )
			return uint32_t{ 0 };
		if ( count > 32 )
			return std::unexpected( error::OUT_OF_RANGE );
		if ( count <= 24 )
			return read_bits24( count );

		const size_t rem_bytes = _in.size() - _byte_pos;
		if ( rem_bytes < 4 && _acc_bits + rem_bytes * 8u < count )
			return std::unexpected( error::UNEXPECTED_EOF );
		const auto lo = read_bits24( 24 );
		if ( !lo )
			return lo;
		const auto hi = read_bits24( static_cast<uint8_t>( count - 24u ) );
		if ( !hi )
			return hi;
		return *lo | ( *hi << 24 );
	}

	/// Reads `count` bits (`0..64`), LSB-first.
	[[nodiscard]] constexpr std::expected<uint64_t, error> read_bits( size_t count ) noexcept
	{
		if ( count > 64 )
			return std::unexpected( error::OUT_OF_RANGE );
		if ( count <= 32 )
		{
			const auto r = read_bits32( static_cast<uint8_t>( count ) );
			if ( !r )
				return std::unexpected( r.error() );
			return static_cast<uint64_t>( *r );
		}
		const size_t rem_bytes = _in.size() - _byte_pos;
		if ( rem_bytes < 8 && _acc_bits + rem_bytes * 8u < count )
			return std::unexpected( error::UNEXPECTED_EOF );
		const auto lo = read_bits32( 32 );
		if ( !lo )
			return std::unexpected( lo.error() );
		const auto hi = read_bits32( static_cast<uint8_t>( count - 32u ) );
		if ( !hi )
			return std::unexpected( hi.error() );
		return static_cast<uint64_t>( *lo ) | ( static_cast<uint64_t>( *hi ) << 32 );
	}

	/// Bulk-reads a contiguous byte span, using `memcpy` when byte-aligned.
	[[nodiscard]] constexpr std::expected<void, error> read_bytes( std::span<uint8_t> dest ) noexcept
	{
		if ( dest.empty() )
			return {};
		const size_t rem_bytes = _in.size() - _byte_pos;
		const size_t buffered_bytes = _acc_bits >> 3u;
		if ( rem_bytes + buffered_bytes < dest.size() )
			return std::unexpected( error::UNEXPECTED_EOF );

		if ( ( _acc_bits & 7u ) == 0 )
		{
			size_t i = 0;
			while ( _acc_bits > 0 && i < dest.size() )
			{
				dest[i++] = static_cast<uint8_t>( _acc & 0xFFu );
				_acc >>= 8;
				_acc_bits = static_cast<uint8_t>( _acc_bits - 8u );
			}
			const size_t tail = dest.size() - i;
			if ( tail > 0 )
			{
				if consteval
				{
					for ( size_t j = 0; j < tail; ++j )
						dest[i + j] = _in[_byte_pos + j];
				}
				else
				{
					std::memcpy( dest.data() + i, _in.data() + _byte_pos, tail );
				}
				_byte_pos += tail;
			}
			return {};
		}

		for ( uint8_t& out_b : dest )
		{
			if ( _acc_bits < 8 )
			{
				_acc |= static_cast<uint32_t>( _in[_byte_pos++] ) << _acc_bits;
				_acc_bits = static_cast<uint8_t>( _acc_bits + 8u );
			}
			out_b = static_cast<uint8_t>( _acc & 0xFFu );
			_acc >>= 8;
			_acc_bits = static_cast<uint8_t>( _acc_bits - 8u );
		}
		return {};
	}

	[[nodiscard]] constexpr std::expected<bool, error> read_bool() noexcept
	{
		const auto bits = read_bits32( 1 );
		if ( !bits )
			return std::unexpected( bits.error() );
		return *bits != 0;
	}

	[[nodiscard]] constexpr std::expected<uint64_t, error> read_ubits( size_t width ) noexcept
	{
		if ( width < 1 || width > 64 )
			return std::unexpected( error::OUT_OF_RANGE );
		return read_bits( width );
	}

	[[nodiscard]] constexpr std::expected<int64_t, error> read_sbits( size_t width ) noexcept
	{
		if ( width < 2 || width > 64 )
			return std::unexpected( error::OUT_OF_RANGE );
		const auto bits = read_bits( width );
		if ( !bits )
			return std::unexpected( bits.error() );
		uint64_t raw = *bits;
		if ( width < 64 && ( raw & ( uint64_t{ 1 } << ( width - 1u ) ) ) != 0 )
			raw |= ~( ( uint64_t{ 1 } << width ) - 1u );
		return static_cast<int64_t>( raw );
	}

	[[nodiscard]] constexpr std::expected<uint64_t, error> read_varuint( size_t max_bytes ) noexcept
	{
		if ( max_bytes != 2u && max_bytes != 4u && max_bytes != 8u )
			return std::unexpected( error::OUT_OF_RANGE );
		const size_t mc = detail::leb128_max_chunks( max_bytes );
		uint64_t out = 0;
		uint8_t shift = 0;
		for ( size_t c = 0; c + 1u < mc; ++c )
		{
			const auto b = read_bits32( 8u );
			if ( !b )
				return std::unexpected( b.error() );
			out |= static_cast<uint64_t>( *b & 0x7Fu ) << shift;
			if ( ( *b & 0x80u ) == 0u )
			{
				if ( c > 0u && ( *b & 0x7Fu ) == 0u )
					return std::unexpected( error::INVALID_VARINT );
				return out;
			}
			shift = static_cast<uint8_t>( shift + 7u );
		}
		const auto b = read_bits32( detail::leb128_rem_bits( max_bytes ) );
		if ( !b )
			return std::unexpected( b.error() );
		if ( *b == 0u )
			return std::unexpected( error::INVALID_VARINT );
		out |= static_cast<uint64_t>( *b ) << shift;
		return out;
	}

	[[nodiscard]] constexpr std::expected<void, error> read_reserved( uint8_t n ) noexcept
	{
		if ( n > 64u )
			return std::unexpected( error::OUT_OF_RANGE );
		if ( n == 0u )
			return {};
		const auto v = read_bits( n );
		if ( !v )
			return std::unexpected( v.error() );
		if ( *v != 0u )
			return std::unexpected( error::INVALID_PADDING );
		return {};
	}

	[[nodiscard]] constexpr std::expected<void, error> read_align( uint8_t a ) noexcept
	{
		if ( a < 2u || a > 64u || !std::has_single_bit( a ) )
			return std::unexpected( error::OUT_OF_RANGE );
		const size_t mask = static_cast<size_t>( a ) - 1u;
		const auto pad = static_cast<uint8_t>( ( a - ( bit_pos() & mask ) ) & mask );
		return read_reserved( pad );
	}

	/// Checks that remaining padding bits in the final partial byte are zero and returns bytes read.
	[[nodiscard]] constexpr std::expected<size_t, error> finish() noexcept
	{
		const auto rem = static_cast<uint8_t>( _acc_bits & 7u );
		if ( rem != 0 )
		{
			if ( ( _acc & ( ( uint32_t{ 1 } << rem ) - 1u ) ) != 0 )
				return std::unexpected( error::INVALID_PADDING );
			_acc >>= rem;
			_acc_bits = static_cast<uint8_t>( _acc_bits - rem );
		}
		_byte_pos -= static_cast<size_t>( _acc_bits ) >> 3u;
		_acc = 0;
		_acc_bits = 0;
		return _byte_pos;
	}

private:
	constexpr std::expected<uint32_t, error> read_bits24( uint8_t count ) noexcept
	{
		while ( _acc_bits < count && _byte_pos < _in.size() )
		{
			_acc |= static_cast<uint32_t>( _in[_byte_pos++] ) << _acc_bits;
			_acc_bits = static_cast<uint8_t>( _acc_bits + 8u );
		}
		if ( _acc_bits < count )
			return std::unexpected( error::UNEXPECTED_EOF );
		const uint32_t out = _acc & ( ( uint32_t{ 1 } << count ) - 1u );
		_acc >>= count;
		_acc_bits = static_cast<uint8_t>( _acc_bits - count );
		return out;
	}

	std::span<const uint8_t> _in;
	size_t _byte_pos = 0;
	uint32_t _acc = 0;
	uint8_t _acc_bits = 0;
};

} // namespace bistro
