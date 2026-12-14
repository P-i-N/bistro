#include <array>
#include <optional>
#include <span>
#include <stddef.h>
#include <stdint.h>
#include <type_traits>

#include <bistro/bistro.hpp>

using namespace bistro;

namespace {

enum class SampleTag : uint8_t
{
	PING = 0,
	COUNT = 1,
	PAYLOAD = 2,
};

enum class DupTag : uint8_t
{
	FIRST = 0,
	SECOND = 1,
	EMPTY = 2,
};

enum class BigTag : uint8_t
{
	V0 = 0,
	V1 = 1,
	V2 = 2,
	V3 = 3,
	V4 = 4,
	V5 = 5,
	V6 = 6,
	V7 = 7,
	V8 = 8,
	V9 = 9,
	V10 = 10,
};

// Verify standard-layout guarantees relied upon by the compact ROM-table interpreter.
static_assert( std::is_standard_layout_v<bytes<8>> );
static_assert( std::is_standard_layout_v<repeated<uint16_t, 8>> );
static_assert( std::is_standard_layout_v<optional<uint32_t>> );

constexpr bool test_optional()
{
	optional<uint16_t> a;
	if ( a.has_value() || static_cast<bool>( a ) || !( a == std::nullopt ) )
		return false;
	if ( a.value_or( 42u ) != 42u )
		return false;

	a = uint16_t{ 123 };
	if ( !a.has_value() || *a != 123u || a != uint16_t{ 123 } )
		return false;

	// Self-aliasing emplace / assignment must preserve value without lifetime UB
	a.emplace( *a );
	if ( !a.has_value() || *a != 123u )
		return false;
	a = *a;
	if ( !a.has_value() || *a != 123u )
		return false;

	const std::optional<uint16_t> std_a = a;
	if ( !std_a || *std_a != 123u || !( a == std_a ) || !( std_a == a ) || ( a != std_a ) )
		return false;

	a = std::nullopt;
	return !a.has_value();
}

constexpr bool test_repeated()
{
	repeated<uint8_t, 4> seq{ { 1, 2, 3 } };
	if ( seq.size() != 3 || seq.capacity() != 4 || seq.empty() || seq.front() != 1 || seq.back() != 3 )
		return false;
	if ( !seq.push_back( 4 ) || seq.push_back( 5 ) )
		return false;
	if ( seq.size() != 4 || seq[3] != 4 )
		return false;
	const std::array<uint8_t, 4> exp4{ 1, 2, 3, 4 };
	if ( !( seq == std::span<const uint8_t>( exp4 ) ) )
		return false;
	seq.pop_back();
	if ( seq.size() != 3 || seq.back() != 3 )
		return false;
	if ( !seq.resize( 4 ) || seq[3] != 0 || seq.resize( 5 ) )
		return false;
	seq.clear();
	if ( !seq.emplace_back( uint8_t{ 7 } ) || seq.size() != 1 || seq[0] != 7 )
		return false;

	// Copying default-constructed repeated<bool, N> must be UB-free under constexpr and UBSan.
	repeated<bool, 8> flags_a{};
	repeated<bool, 8> flags_b = flags_a;
	return flags_b.empty();
}

constexpr bool test_bytes()
{
	bytes<4> b{ { 0xAAu, 0xBBu } };
	if ( b.size() != 2 || b[0] != 0xAAu || b[1] != 0xBBu )
		return false;
	const std::array<uint8_t, 3> src{ 1, 2, 3 };
	if ( !b.assign( src ) || b.size() != 3 || b[2] != 3 )
		return false;
	const std::array<uint8_t, 5> big{ 1, 2, 3, 4, 5 };
	if ( b.assign( big ) || b.size() != 3 )
		return false;
	return true;
}

enum class StrUnionTag : uint8_t
{
	NONE = 0,
	TEXT = 1,
	NUM = 2,
};

struct DerivedStrUnion : union_of<StrUnionTag, unit, string<8>, uint32_t>
{
	using base_type = union_of<StrUnionTag, unit, string<8>, uint32_t>;
	using base_type::base_type;
	using base_type::operator=;
};

constexpr bool test_union_of_and_match()
{
	using U = union_of<SampleTag, unit, uint32_t, bytes<8>>;
	static_assert( std::is_standard_layout_v<U> );

	U u;
	if ( u.tag() != SampleTag::PING || !u.holds<SampleTag::PING>() || !holds_alternative<unit>( u ) )
		return false;

	u = uint32_t{ 99 };
	if ( u.tag() != SampleTag::COUNT || !u.holds<uint32_t>() )
		return false;
	const auto* count_ptr = get_if<uint32_t>( &u );
	if ( !count_ptr || *count_ptr != 99u )
		return false;

	// Self-aliasing assignment and emplace on active union alternative
	u = *count_ptr;
	if ( !u.holds<uint32_t>() || *get_if<uint32_t>( &u ) != 99u )
		return false;
	u.emplace<SampleTag::COUNT>( *get_if<uint32_t>( &u ) );
	if ( !u.holds<uint32_t>() || *get_if<uint32_t>( &u ) != 99u )
		return false;

	const int r1 = match(
	  u,
	  []( union_tag<SampleTag::PING> ) { return 1; },
	  []( uint32_t v ) { return static_cast<int>( v ); },
	  []( std::span<const uint8_t> raw ) { return static_cast<int>( raw.size() ); } );
	if ( r1 != 99 )
		return false;

	// Catch-all fallback arm via bistro::otherwise_t
	const int r_fb = match(
	  u,
	  []( union_tag<SampleTag::PING> ) { return 1; },
	  []( otherwise_t ) { return -1; } );
	if ( r_fb != -1 )
		return false;

	u.emplace<SampleTag::PAYLOAD>( std::array<uint8_t, 2>{ 0xABu, 0xCDu } );
	const int r2 = match(
	  u,
	  []( union_tag<SampleTag::PING> ) { return 1; },
	  []( uint32_t v ) { return static_cast<int>( v ); },
	  []( std::span<const uint8_t> raw ) { return static_cast<int>( raw.size() ); } );
	if ( r2 != 2 )
		return false;

	// Duplicate alternative types disambiguated by union_tag
	using D = union_of<DupTag, uint8_t, uint8_t, unit>;
	const D d = D::make<DupTag::SECOND>( uint8_t{ 7 } );
	if ( d.tag() != DupTag::SECOND || !d.holds<DupTag::SECOND>() )
		return false;
	const auto* v = get_if<DupTag::SECOND>( &d );
	if ( !v || *v != 7u )
		return false;

	const int r3 = match(
	  d,
	  []( union_tag<DupTag::FIRST>, uint8_t x ) { return static_cast<int>( x ) + 10; },
	  []( union_tag<DupTag::SECOND>, uint8_t x ) { return static_cast<int>( x ) + 20; },
	  []( union_tag<DupTag::EMPTY> ) { return 0; } );
	if ( r3 != 27 )
		return false;

	// > 8 variants exercises balanced union_tree & multi-chunk switch dispatch + equality
	using Big = union_of<BigTag, unit, uint8_t, uint16_t, uint32_t, uint64_t, int8_t, int16_t, int32_t, int64_t, float, double>;
	static_assert( std::is_standard_layout_v<Big> );
	const Big b1 = Big::make<BigTag::V10>( 3.5 );
	const Big b2 = Big::make<BigTag::V10>( 3.5 );
	if ( !( b1 == b2 ) )
		return false;
	const int rb = match(
	  b1,
	  []( double x ) { return static_cast<int>( x * 2.0 ); },
	  []( otherwise_t ) { return 0; } );
	if ( rb != 7 )
		return false;

	// Derived union match on const lvalue, mutable lvalue, rvalue, and string<N> -> std::string_view arm
	DerivedStrUnion du{};
	string<8> hello{};
	if ( !hello.assign( "bistro" ) )
		return false;
	du.emplace<StrUnionTag::TEXT>( hello );
	const DerivedStrUnion& cdu = du;
	const size_t sv_len = match(
	  cdu,
	  []( union_tag<StrUnionTag::NONE> ) { return size_t{ 0 }; },
	  []( std::string_view sv ) { return sv.size(); },
	  []( const uint32_t& n ) { return static_cast<size_t>( n ); } );
	if ( sv_len != 6 )
		return false;

	const uint32_t rval_res = match(
	  DerivedStrUnion{ uint32_t{ 77 } },
	  []( union_tag<StrUnionTag::NONE> ) { return uint32_t{ 0 }; },
	  []( const string<8>& s ) { return static_cast<uint32_t>( s.size() ); },
	  []( uint32_t&& n ) { return n + 1u; } );
	return rval_res == 78u;
}

constexpr bool test_string()
{
	static_assert( std::is_standard_layout_v<string<16>> );

	string<6> s{};
	if ( !s.empty() || s.size() != 0 || s.view() != "" )
		return false;

	if ( !s.assign( "hi!" ) || s.view() != "hi!" )
		return false;
	if ( s.assign( "1234567" ) )
		return false;

	// Truncate on UTF-8 codepoint boundary: "ab€" is 5 bytes (2 + 3), "ab€x" -> cap 4 truncates before '€' to "ab"
	string<4> t{};
	if ( !t.assign_truncated( "ab\xE2\x82\xACx" ) )
		return false;
	if ( t.view() != "ab" || t.size() != 2 )
		return false;

	// Invalid UTF-8 (including after the truncation boundary or overlong sequences) must fail and preserve t
	if ( t.assign_truncated( "abcd\xFF" ) || t.view() != "ab" )
		return false;
	if ( t.assign_truncated( "a\xC0\xAF" ) || t.view() != "ab" )
		return false;

	// "€" is 3 bytes: cap 2 truncates to empty ""
	string<2> empty_utf8{};
	if ( !empty_utf8.assign_truncated( "\xE2\x82\xAC" ) || !empty_utf8.empty() )
		return false;

	// repeated::assign_truncated
	repeated<uint8_t, 3> rep{};
	constexpr std::array<uint8_t, 5> src{ 10, 20, 30, 40, 50 };
	rep.assign_truncated( src );
	if ( rep.size() != 3 || rep[0] != 10 || rep[2] != 30 )
		return false;

	s.clear();
	return s.empty();
}

static_assert( test_optional() );
static_assert( test_repeated() );
static_assert( test_bytes() );
static_assert( test_union_of_and_match() );
static_assert( test_string() );

} // namespace

int main()
{
	return ( test_optional() && test_repeated() && test_bytes() && test_union_of_and_match() && test_string() ) ? 0 : 1;
}
