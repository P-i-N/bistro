#include <array>
#include <stdint.h>

#include <bistro/bistro.hpp>

struct Unknown
{
	uint8_t x = 0;
};

void trigger()
{
	std::array<uint8_t, 4> buf{};
	Unknown u{};
	static_cast<void>( bistro::encode( u, buf ) );
}
