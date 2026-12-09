#include <stdint.h>

#include <bistro/union_of.hpp>

enum class T : uint8_t
{
	A = 0,
	B = 1,
};

int trigger( const bistro::union_of<T, uint8_t, float>& u )
{
	return bistro::match(
	  u,
	  []( uint8_t x ) { return static_cast<int>( x ); },
	  []( float f ) { return static_cast<int>( f ); },
	  []( double d ) { return static_cast<int>( d ); } );
}
