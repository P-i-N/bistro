#include <stdint.h>

#include <bistro/union_of.hpp>

enum class T : uint8_t
{
	A = 0,
	B = 1,
};

void trigger( const bistro::union_of<T, uint8_t, float>& u )
{
	static_cast<void>( bistro::match(
	  u,
	  []( uint8_t x ) -> int { return static_cast<int>( x ); },
	  []( float f ) -> float { return f; } ) );
}
