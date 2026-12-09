#include <stdint.h>

#include <bistro/union_of.hpp>

enum class T : uint8_t
{
	A = 0,
	B = 1,
};

int trigger( const bistro::union_of<T, uint8_t, uint8_t>& u )
{
	return bistro::match( u, []( uint8_t x ) { return static_cast<int>( x ); } );
}
