#include <array>
#include <stddef.h>
#include <stdint.h>

#include <bistro/bistro.hpp>

using namespace bistro;

namespace {

// Hand-defined 64-field message to verify 64-bit zero-suppression mask handling.
struct Mask64Msg
{
	uint8_t f[64]{};
};

consteval std::array<detail::field_desc, 64> make_mask64_fields()
{
	std::array<detail::field_desc, 64> out{};
	for ( uint16_t i = 0; i < 64; ++i )
		out[i] = { static_cast<uint8_t>( detail::OP_UBITS | detail::FL_MASKABLE ), 8, 0, 1, i, 0 };
	return out;
}

} // namespace

namespace bistro {

template <>
struct traits<Mask64Msg>
{
	static constexpr uint32_t schema_hash = 0x12345678u;
	static constexpr bool is_message = true;
	static constexpr bool can_be_zero = true;
	static constexpr size_t mask_bits = 64;
	static constexpr size_t max_bits = 1 + 64 * 8;
	static constexpr size_t max_bytes = ( max_bits + 7 ) / 8;
	static constexpr uint32_t features = FEAT_MSG_MASK | FEAT_BITS64;
	static inline constexpr auto fields = make_mask64_fields();
	static inline constexpr detail::type_desc desc = {
		detail::TK_MESSAGE,
		64,
		64,
		detail::pack_align_flags( alignof( Mask64Msg ), true ),
		sizeof( Mask64Msg ),
		65,
		fields.data(),
		nullptr,
	};
};

} // namespace bistro

namespace {

bool test_mask64_message()
{
	Mask64Msg tx{};
	tx.f[0] = 0x11u;
	tx.f[63] = 0x99u;

	// Mode 1: 1 header bit + 64 mask bits + 2 * 8 data bits = 81 bits = 11 bytes
	if ( encoded_bits( tx ) != 81 || encoded_size( tx ) != 11 )
		return false;

	std::array<uint8_t, traits<Mask64Msg>::max_bytes> wire{};
	const auto written = encode( tx, wire );
	if ( !written || *written != 11 )
		return false;

	// Dirty target struct must have all omitted fields reset to 0
	Mask64Msg rx{};
	rx.f[1] = 0xFFu;
	rx.f[32] = 0xEEu;
	rx.f[62] = 0xDDu;
	const auto read = decode( std::span<const uint8_t>( wire ).first( *written ), rx );
	if ( !read || *read != 11 )
		return false;

	return rx.f[0] == 0x11u && rx.f[1] == 0 && rx.f[32] == 0 && rx.f[62] == 0 && rx.f[63] == 0x99u;
}

} // namespace

int main()
{
	return test_mask64_message() ? 0 : 1;
}
