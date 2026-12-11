#include <array>
#include <bit>
#include <limits>
#include <stddef.h>
#include <stdint.h>
#include <type_traits>

#include "commands.bistro.hpp"

using namespace bist::commands;
using namespace bist::common;

namespace {

static_assert( std::is_standard_layout_v<Packet> );
static_assert( std::is_standard_layout_v<DuplicateTypes> );
static_assert( MAX_VALUES == 16u );
static_assert( MAX_RAW_BYTES == 8u );
static_assert( MAC_LEN == 4u );
static_assert( bistro::traits<BootloaderCommand>::schema_hash != 0 );
static_assert( bistro::traits<BootloaderCommand>::schema_hash != bistro::traits<WeaponStatus>::schema_hash );
static_assert( bistro::enum_traits<Command>::schema_hash != 0 );
static_assert( !bistro::traits<NonZeroMessage>::can_be_zero );
static_assert( !bistro::traits<CompoundArrays>::can_be_zero );
// Unified maskability: optional & <=1-bit zero fields are non-maskable
static_assert( bistro::traits<WeaponStatus>::mask_bits == 6 );
static_assert( bistro::traits<UnmaskedMessage>::mask_bits == 0 );
static_assert( bistro::traits<NonZeroMessage>::mask_bits == 1 );
// Per-type feature pruning: BootloaderCommand & AccelVec do not pull in unused 64-bit / float paths
static_assert( ( bistro::traits<BootloaderCommand>::own_features & ( bistro::FEAT_BITS64 | bistro::FEAT_UNORM ) ) == 0 );
static_assert( bistro::traits<AccelVec>::own_features == bistro::FEAT_SNORM );

bool test_bootloader_golden_bytes()
{
	// Full Mode 0: hdr=0 (1b), request_id=5 (6b), failed=true (1b), cmd=WRITE=6 (3b), param=0xA5 (8b) = 19b (3B)
	const BootloaderCommand full{
		.request_id = 5,
		.failed = true,
		.cmd = Command::WRITE,
		.param = 0xA5u,
	};
	if ( bistro::encoded_bits( full ) != 19 || bistro::encoded_size( full ) != 3 )
		return false;

	std::array<uint8_t, bistro::traits<BootloaderCommand>::max_bytes> wire{};
	const auto written = bistro::encode( full, wire );
	if ( !written || *written != 3 )
		return false;
	if ( wire[0] != 0x8Au || wire[1] != 0x2Eu || wire[2] != 0x05u )
		return false;

	BootloaderCommand rx{};
	const auto read = bistro::decode( wire, rx );
	if ( !read || *read != 3 || !( rx == full ) )
		return false;

	// Sparse Mode 1 (param == 0): 1 + 3 + 6 + 1 + 3 = 14b (2B)
	const BootloaderCommand sparse{
		.request_id = 5,
		.failed = false,
		.cmd = Command::VERSION,
		.param = 0,
	};
	if ( bistro::encoded_bits( sparse ) != 14 || bistro::encoded_size( sparse ) != 2 )
		return false;
	const auto w2 = bistro::encode( sparse, wire );
	if ( !w2 || *w2 != 2 )
		return false;

	// Decode into dirty struct
	rx.param = 0xFFu;
	rx.failed = true;
	const auto r2 = bistro::decode( std::span<const uint8_t>( wire ).first( *w2 ), rx );
	return r2 && *r2 == 2 && rx == sparse;
}

bool test_weapon_status_and_quantized_zero()
{
	static_assert( sizeof( WeaponStatus ) == 44 ); // Reordered by alignment (48 without reordering)

	// Sparse telemetry with 16 values: Mode 1 saves 1 bit on length (4b instead of 5b)
	WeaponStatus tx{
		.accel = std::nullopt,
		.battery = 1.0f,
		.flags = 0,
		.last_shot_delta = 255,
		.shot_counter = 12,
		.ammo = 30,
		.values = { { 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 } },
	};

	std::array<uint8_t, bistro::traits<WeaponStatus>::max_bytes> wire{};
	const auto written = bistro::encode( tx, wire );
	if ( !written || *written != bistro::encoded_size( tx ) )
		return false;

	WeaponStatus rx{};
	rx.flags = 0xFFFFu;
	rx.accel = AccelVec{ 1.0f, -1.0f, 0.0f };
	const auto read = bistro::decode( std::span<const uint8_t>( wire ).first( *written ), rx );
	if ( !read || *read != *written || !( rx == tx ) )
		return false;

	// Negative zero & near-zero quantized suppression: -0.0f and 0.01f (unorm4 q == 0) suppress to 1B (8 bits)!
	for ( float near_zero : { -0.0f, 0.01f } )
	{
		WeaponStatus nz{
			.battery = near_zero,
		};
		if ( !bistro::is_zero( nz ) )
			return false;
		const auto wz = bistro::encode( nz, wire );
		if ( !wz || *wz != 1 || bistro::encoded_bits( nz ) != 8 ) // Mode 1: 1 + 6 (mask) + 1 (accel=None) = 8b = 1B
			return false;
		static_cast<void>( rx.values.push_back( 9 ) );
		rx.accel = AccelVec{ 0.5f, 0.5f, 0.5f };
		const auto rz = bistro::decode( std::span<const uint8_t>( wire ).first( *wz ), rx );
		if ( !rz || *rz != 1 || rx.battery != 0.0f || std::bit_cast<uint32_t>( rx.battery ) != 0u ||
		     rx.accel.has_value() || !rx.values.empty() )
			return false;
	}

	// Out-of-range unorm must NOT be treated as zero and must fail with OUT_OF_RANGE
	{
		WeaponStatus bad{ .battery = 1.5f };
		if ( bistro::is_zero( bad ) )
			return false;
		const auto wb = bistro::encode( bad, wire );
		if ( wb.has_value() || wb.error() != bistro::error::OUT_OF_RANGE )
			return false;
	}

	return true;
}

bool test_unmasked_and_m1_messages()
{
	std::array<uint8_t, 16> wire{};

	// UnmaskedMessage has M == 0 -> 0 header bits (4 inline bits when empty)
	const UnmaskedMessage um_empty{};
	if ( bistro::encoded_bits( um_empty ) != 4 || bistro::encoded_size( um_empty ) != 1 )
		return false;
	const auto wu0 = bistro::encode( um_empty, wire );
	if ( !wu0 || *wu0 != 1 )
		return false;
	UnmaskedMessage um_rx{};
	um_rx.opt_u32 = 123u;
	um_rx.flag = true;
	const auto ru0 = bistro::decode( std::span<const uint8_t>( wire ).first( *wu0 ), um_rx );
	if ( !ru0 || *ru0 != 1 || !( um_rx == um_empty ) )
		return false;

	// NonZeroMessage has M == 1 -> Mode 1 omits the 1-bit mask (1 hdr + 2b Ping = 3 bits = 1B when tag_id == 0)
	NonZeroMessage nz0{};
	nz0.required_pkt = Packet::make_Ping();
	nz0.tag_id = 0;
	if ( bistro::encoded_bits( nz0 ) != 3 || bistro::encoded_size( nz0 ) != 1 )
		return false;
	const auto wn0 = bistro::encode( nz0, wire );
	if ( !wn0 || *wn0 != 1 )
		return false;
	NonZeroMessage nz_rx{};
	nz_rx.tag_id = 0xEEu;
	const auto rn0 = bistro::decode( std::span<const uint8_t>( wire ).first( *wn0 ), nz_rx );
	if ( !rn0 || *rn0 != 1 || nz_rx.tag_id != 0 || !nz_rx.required_pkt.holds<Packet::Tag::Ping>() )
		return false;

	// When tag_id != 0, Mode 0 is used: 1 hdr + 2b Ping + 8b tag_id = 11 bits = 2B
	nz0.tag_id = 77;
	if ( bistro::encoded_bits( nz0 ) != 11 || bistro::encoded_size( nz0 ) != 2 )
		return false;
	const auto wn1 = bistro::encode( nz0, wire );
	if ( !wn1 || *wn1 != 2 )
		return false;
	const auto rn1 = bistro::decode( std::span<const uint8_t>( wire ).first( *wn1 ), nz_rx );
	return rn1 && *rn1 == 2 && nz_rx == nz0;
}

bool test_union_packet_and_match()
{
	Packet pkt = Packet::make_boot( BootloaderCommand{
		.request_id = 7,
		.failed = false,
		.cmd = Command::RUN,
		.param = 42,
	} );

	std::array<uint8_t, bistro::traits<Packet>::max_bytes> wire{};
	const auto written = bistro::encode( pkt, wire );
	if ( !written )
		return false;

	Packet rx{};
	const auto read = bistro::decode( std::span<const uint8_t>( wire ).first( *written ), rx );
	if ( !read || *read != *written )
		return false;

	const uint8_t param = bistro::match(
	  rx,
	  []( bistro::union_tag<Packet::Tag::Ping> ) { return uint8_t{ 0 }; },
	  []( const BootloaderCommand& b ) { return b.param; },
	  []( const WeaponStatus& w ) { return w.ammo; } );
	if ( param != 42 )
		return false;

	// Catch-all fallback arm on generated union
	const uint8_t only_ping = bistro::match(
	  rx,
	  []( bistro::union_tag<Packet::Tag::Ping> ) { return uint8_t{ 1 }; },
	  []( bistro::otherwise_t ) { return uint8_t{ 99 }; } );
	return only_ping == 99;
}

bool test_empty_and_single_variant()
{
	std::array<uint8_t, 4> wire{};

	const EmptyStruct es{};
	if ( bistro::encoded_bits( es ) != 0 || bistro::encoded_size( es ) != 0 )
		return false;
	const auto wes = bistro::encode( es, wire );
	if ( !wes || *wes != 0 )
		return false;
	EmptyStruct es_rx{};
	const auto res = bistro::decode( std::span<const uint8_t>{}, es_rx );
	if ( !res || *res != 0 )
		return false;

	const EmptyMessage em{};
	if ( bistro::encoded_bits( em ) != 0 || bistro::encoded_size( em ) != 0 )
		return false;
	const auto wem = bistro::encode( em, wire );
	if ( !wem || *wem != 0 )
		return false;
	EmptyMessage em_rx{};
	const auto rem = bistro::decode( std::span<const uint8_t>{}, em_rx );
	if ( !rem || *rem != 0 )
		return false;

	const SingleVariant sv{};
	if ( bistro::encoded_bits( sv ) != 0 || bistro::encoded_size( sv ) != 0 )
		return false;
	const auto wsv = bistro::encode( sv, wire );
	if ( !wsv || *wsv != 0 )
		return false;
	SingleVariant sv_rx{};
	const auto rsv = bistro::decode( std::span<const uint8_t>{}, sv_rx );
	return rsv && *rsv == 0 && sv_rx.holds<SingleVariant::Tag::Only>();
}

bool test_kitchen_sink_compound_and_errors()
{
	// optional ubits4[..4]: distinguish nullopt vs Some([]) vs Some([0, 15])
	KitchenSink tx{};
	tx.s16 = -300;
	tx.s32 = -100000;
	tx.u32 = 0x123456u;
	tx.u64 = 0x0102030405060708ULL;
	tx.s64 = -9876543210123LL;
	tx.f16 = bistro::float16::from_float( -3.5f );
	tx.f32 = 1.25f;
	tx.f64 = -42.5;
	tx.u5 = 1.0f;
	tx.s5 = -1.0f;
	tx.u24 = 0.5f;
	tx.s24 = -0.5f;
	tx.raw = { { 0xDEu, 0xADu, 0xBEu, 0xEFu } };
	tx.mac = { 0x11u, 0x22u, 0x33u, 0x44u };
	tx.fixed_arr = { 1, 2, 3, 7 };
	tx.opt_arr = bistro::repeated<uint8_t, 4>{}; // Some([])!
	tx.opt_pkt = Packet::make_Ping();            // Some(Ping)
	tx.i8 = -128;
	tx.u1 = 1;
	tx.u64_fixed = 0xFEEDFACECAFEBEEFULL;
	tx.s64_fixed = std::numeric_limits<int64_t>::min();
	tx.single_bounded = { { 9 } }; // Max == 1 -> non-maskable inline 1-bit len
	tx.dup = DuplicateTypes::make_channel( 12 );

	std::array<uint8_t, bistro::traits<KitchenSink>::max_bytes> wire{};
	const auto written = bistro::encode( tx, wire );
	if ( !written || *written != bistro::encoded_size( tx ) )
		return false;

	KitchenSink rx{};
	const auto read = bistro::decode( std::span<const uint8_t>( wire ).first( *written ), rx );
	if ( !read || *read != *written )
		return false;
	if ( rx.s16 != tx.s16 || rx.s32 != tx.s32 || rx.u32 != tx.u32 || rx.u64 != tx.u64 || rx.s64 != tx.s64 )
		return false;
	if ( rx.f16 != tx.f16 || rx.f32 != tx.f32 || rx.f64 != tx.f64 )
		return false;
	if ( rx.raw != tx.raw || rx.mac != tx.mac || rx.fixed_arr != tx.fixed_arr )
		return false;
	if ( !rx.opt_arr.has_value() || !rx.opt_arr->empty() )
		return false;
	if ( !rx.opt_pkt.has_value() || !rx.opt_pkt->holds<Packet::Tag::Ping>() )
		return false;
	if ( rx.i8 != -128 || rx.u1 != 1 || rx.u64_fixed != tx.u64_fixed || rx.s64_fixed != tx.s64_fixed )
		return false;
	if ( rx.single_bounded.size() != 1 || rx.single_bounded[0] != 9 )
		return false;
	if ( !rx.dup.has_value() || !rx.dup->holds<DuplicateTypes::Tag::channel>() ||
	     *rx.dup->get_if<DuplicateTypes::Tag::channel>() != 12 )
		return false;

	// CompoundArrays (fixed array of structs + bounded array of messages + non-zeroable nested message)
	{
		CompoundArrays ca{};
		ca.fixed_vecs[0] = AccelVec{ -1.0f, 0.0f, 1.0f };
		ca.fixed_vecs[1] = AccelVec{ 0.0001f, -0.0001f, 0.0f }; // near-zero snorm10 -> quantizes to 0!
		static_cast<void>( ca.cmds.push_back( BootloaderCommand{ 3, true, Command::HALT, 9 } ) );
		ca.nz.required_pkt = Packet::make_Ping();
		ca.nz.tag_id = 0;

		std::array<uint8_t, bistro::traits<CompoundArrays>::max_bytes> ca_wire{};
		const auto cw = bistro::encode( ca, ca_wire );
		if ( !cw || *cw != bistro::encoded_size( ca ) )
			return false;
		CompoundArrays ca_rx{};
		const auto cr = bistro::decode( std::span<const uint8_t>( ca_wire ).first( *cw ), ca_rx );
		if ( !cr || *cr != *cw || ca_rx.cmds.size() != 1 || ca_rx.cmds[0].cmd != Command::HALT )
			return false;
		if ( ca_rx.fixed_vecs[0].x != -1.0f || ca_rx.fixed_vecs[1].x != 0.0f )
			return false;
	}

	// Invalid enum on encode -> OUT_OF_RANGE
	{
		BootloaderCommand bad{};
		bad.cmd = static_cast<Command>( 7 );
		std::array<uint8_t, 4> small{};
		const auto res = bistro::encode( bad, small );
		if ( res.has_value() || res.error() != bistro::error::OUT_OF_RANGE )
			return false;
	}

	// Invalid enum on decode -> INVALID_ENUM
	{
		// Mode 0: hdr=0 (1b), request_id=0 (6b), failed=0 (1b), cmd=7 (3b), param=0 (8b)
		const std::array<uint8_t, 3> bad_enum{ 0x00u, 0x07u, 0x00u };
		BootloaderCommand out{};
		const auto res = bistro::decode( bad_enum, out );
		if ( res.has_value() || res.error() != bistro::error::INVALID_ENUM )
			return false;
	}

	// Invalid union tag on decode -> INVALID_TAG (tag=3 for 3-variant Packet)
	{
		const std::array<uint8_t, 1> bad_tag{ 0x03u };
		Packet out{};
		const auto res = bistro::decode( bad_tag, out );
		if ( res.has_value() || res.error() != bistro::error::INVALID_TAG )
			return false;
	}

	return true;
}

} // namespace

int main()
{
	return ( test_bootloader_golden_bytes() && test_weapon_status_and_quantized_zero() &&
	         test_unmasked_and_m1_messages() && test_union_packet_and_match() &&
	         test_empty_and_single_variant() && test_kitchen_sink_compound_and_errors() )
	         ? 0
	         : 1;
}
