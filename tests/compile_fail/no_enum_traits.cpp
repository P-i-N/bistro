#include <array>
#include <stddef.h>
#include <stdint.h>

#include <bistro/bistro.hpp>

enum class UnknownEnum : uint8_t
{
	A = 0,
};

struct Holder
{
	UnknownEnum e = UnknownEnum::A;
};

namespace bistro {
template <>
struct traits<Holder>
{
	static constexpr uint32_t schema_hash = 0;
	static constexpr bool is_message = false;
	static constexpr bool can_be_zero = true;
	static constexpr size_t mask_bits = 0;
	static constexpr size_t max_bits = 8;
	static constexpr size_t max_bytes = 1;
	static constexpr uint32_t features = FEAT_ENUM;
	static inline constexpr detail::field_desc fields[] = {
		{ detail::OP_ENUM, 0, 8, 0, 0, 1, static_cast<uint16_t>( offsetof( Holder, e ) ) },
	};
	static inline constexpr detail::sub_ref subs[] = {
		detail::sub_ref{ .fn = &detail::enum_valid_wrap<UnknownEnum> },
	};
	static inline constexpr detail::type_desc desc = {
		detail::pack_type_kind( detail::TK_STRUCT, false, true, alignof( Holder ) ),
		0,
		1,
		1,
		static_cast<uint16_t>( sizeof( Holder ) ),
		8,
		fields,
		subs,
	};
};
} // namespace bistro

void trigger()
{
	std::array<uint8_t, 4> buf{};
	Holder h{};
	static_cast<void>( bistro::encode( h, buf ) );
}
