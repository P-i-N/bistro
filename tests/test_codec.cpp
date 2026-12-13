#include <array>
#include <stddef.h>
#include <stdint.h>

#include <bistro/bistro.hpp>

using namespace bistro;

namespace {

// Hand-defined 32-field message to verify 32-bit zero-suppression mask ceiling (including bit 31).
struct Mask32Msg
{
	uint8_t f[32]{};
};

consteval std::array<detail::field_desc, 32> make_mask32_fields()
{
	std::array<detail::field_desc, 32> out{};
	for ( uint16_t i = 0; i < 32; ++i )
		out[i] = { static_cast<uint8_t>( detail::OP_UBITS | detail::FL_MASKABLE ), 8, 0, 0, detail::pack_offset_esz( i, 1 ) };
	return out;
}

} // namespace

namespace bistro {

template <>
struct traits<Mask32Msg>
{
	static constexpr uint32_t schema_hash = 0x12345678u;
	static constexpr bool is_message = true;
	static constexpr bool can_be_zero = true;
	static constexpr size_t mask_bits = 32;
	static constexpr size_t max_bits = 1 + 32 * 8;
	static constexpr size_t max_bytes = ( max_bits + 7 ) / 8;
	static constexpr uint32_t features = FEAT_MSG_MASK;
	static inline constexpr auto fields = make_mask32_fields();
	static inline constexpr detail::type_desc desc = {
		detail::TK_MESSAGE,
		32,
		32,
		static_cast<uint8_t>( max_bytes ),
		detail::pack_size_flags( sizeof( Mask32Msg ), alignof( Mask32Msg ), true ),
		33,
		fields.data(),
		nullptr,
	};
};

} // namespace bistro

namespace {

bool test_mask32_message()
{
	static_assert( sizeof( detail::field_desc ) == 6 );

	Mask32Msg tx{};
	tx.f[0] = 0x11u;
	tx.f[31] = 0x99u;

	// Mode 1: 1 header bit + 32 mask bits + 2 * 8 data bits = 49 bits = 7 bytes
	if ( encoded_bits( tx ) != 49 || encoded_size( tx ) != 7 )
		return false;

	std::array<uint8_t, traits<Mask32Msg>::max_bytes> wire{};
	const auto written = encode( tx, wire );
	if ( !written || *written != 7 )
		return false;

	// Short buffer (6 bytes < 7 bytes) must return BUFFER_TOO_SMALL
	std::array<uint8_t, 6> short_buf{};
	const auto short_res = encode( tx, short_buf );
	if ( short_res || short_res.error() != error::BUFFER_TOO_SMALL )
		return false;

	// Tight buffer (7 bytes < max_bytes=33) must still succeed for sparse 7-byte payload
	std::array<uint8_t, 7> tight_buf{};
	const auto tight_res = encode( tx, tight_buf );
	if ( !tight_res || *tight_res != 7 )
		return false;

	// Dirty target struct must have all omitted fields reset to 0
	Mask32Msg rx{};
	rx.f[1] = 0xFFu;
	rx.f[16] = 0xEEu;
	rx.f[30] = 0xDDu;
	const auto read = decode( std::span<const uint8_t>( wire ).first( *written ), rx );
	if ( !read || *read != 7 )
		return false;

	return rx.f[0] == 0x11u && rx.f[1] == 0 && rx.f[16] == 0 && rx.f[30] == 0 && rx.f[31] == 0x99u;
}

} // namespace

int main()
{
	return test_mask32_message() ? 0 : 1;
}
