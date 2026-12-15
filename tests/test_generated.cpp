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
static_assert( bistro::traits<BootloaderCommand>::schema_hash != bistro::traits<DeviceStatus>::schema_hash );
static_assert( bistro::enum_traits<Command>::schema_hash != 0 );
static_assert( !bistro::traits<NonZeroMessage>::can_be_zero );
static_assert( !bistro::traits<CompoundArrays>::can_be_zero );
// Unified maskability: optional & <=1-bit zero fields are non-maskable
static_assert( bistro::traits<DeviceStatus>::mask_bits == 6 );
static_assert( bistro::traits<UnmaskedMessage>::mask_bits == 0 );
static_assert( bistro::traits<NonZeroMessage>::mask_bits == 1 );
// Per-type feature pruning: BootloaderCommand & AccelVec do not pull in unused 64-bit / float paths
static_assert( ( bistro::traits<BootloaderCommand>::own_features & ( bistro::FEAT_BITS64 | bistro::FEAT_QNORM ) ) == 0 );
static_assert( bistro::traits<AccelVec>::own_features == bistro::FEAT_QNORM );
static_assert( ( bistro::traits<AlignMessage>::own_features & bistro::FEAT_PAD_ALIGN ) != 0 );
static_assert( bistro::traits<AlignMessage>::desc.has_align() );
static_assert( !bistro::traits<BootloaderCommand>::desc.has_align() );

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

bool test_device_status_and_quantized_zero()
{
	static_assert( sizeof( DeviceStatus ) == 48 ); // Schema field order by default (44 with --pack-layout)

	// Sparse telemetry with 16 values: Mode 1 saves 1 bit on length (4b instead of 5b)
	DeviceStatus tx{
		.event_counter = 12,
		.accel = std::nullopt,
		.battery = 1.0f,
		.load_pct = 30,
		.status_flags = 0,
		.last_event_delta = 255,
		.values = { { 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 } },
	};

	std::array<uint8_t, bistro::traits<DeviceStatus>::max_bytes> wire{};
	const auto written = bistro::encode( tx, wire );
	if ( !written || *written != bistro::encoded_size( tx ) )
		return false;

	DeviceStatus rx{};
	rx.status_flags = 0xFFFFu;
	rx.accel = AccelVec{ 1.0f, -1.0f, 0.0f };
	const auto read = bistro::decode( std::span<const uint8_t>( wire ).first( *written ), rx );
	if ( !read || *read != *written || !( rx == tx ) )
		return false;

	// Negative zero & near-zero quantized suppression: -0.0f and 0.01f (unorm4 q == 0) suppress to 1B (8 bits)!
	for ( float near_zero : { -0.0f, 0.01f } )
	{
		DeviceStatus nz{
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
		DeviceStatus bad{ .battery = 1.5f };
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

	// Match on const lvalue generated union (README.md pattern) and rvalue generated union
	const Packet& crx = rx;
	const uint8_t param = bistro::match(
	  crx,
	  []( bistro::union_tag<Packet::Tag::Ping> ) { return uint8_t{ 0 }; },
	  []( const BootloaderCommand& b ) { return b.param; },
	  []( const DeviceStatus& s ) { return s.load_pct; } );
	if ( param != 42 )
		return false;

	const uint8_t rval_param = bistro::match(
	  Packet::make_boot( BootloaderCommand{ .request_id = 3, .failed = true, .cmd = Command::HALT, .param = 77 } ),
	  []( bistro::union_tag<Packet::Tag::Ping> ) { return uint8_t{ 0 }; },
	  []( BootloaderCommand&& b ) { return b.param; },
	  []( const DeviceStatus& s ) { return s.load_pct; } );
	if ( rval_param != 77 )
		return false;

	// Self-aliasing assignment from active alternative reference
	rx = *bistro::get_if<BootloaderCommand>( &rx );
	if ( !rx.holds<BootloaderCommand>() || bistro::get_if<BootloaderCommand>( &rx )->param != 42 )
		return false;

	// Catch-all fallback arm on generated union
	const uint8_t only_ping = bistro::match(
	  crx,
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
	tx.u24 = 5.0f;
	tx.s24 = -2.5f;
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

bool test_range_fixed_and_qnorm()
{
	RangeFixedStruct tx{};
	tx.offset_u = 17;
	tx.offset_s = -3;
	tx.neg_only = -42;
	tx.temp_c = 23.5f;
	tx.level = 15.5f;
	tx.ratio = 0.5f;
	tx.sym = 0.0f;
	RangeFixedStruct min_ok{};
	min_ok.offset_u = 10;
	min_ok.neg_only = -100;
	min_ok.level = 10.0f;
	if ( bistro::encoded_bits( min_ok ) != 4u + 4u + 7u + 9u + 5u + 8u + 8u )
		return false;

	std::array<uint8_t, bistro::traits<RangeFixedStruct>::max_bytes> wire{};
	const auto w = bistro::encode( tx, wire );
	if ( !w || *w != bistro::encoded_size( tx ) )
		return false;

	RangeFixedStruct rx{};
	const auto r = bistro::decode( std::span<const uint8_t>( wire ).first( *w ), rx );
	if ( !r || *r != *w )
		return false;
	if ( rx.offset_u != 17 || rx.offset_s != -3 || rx.neg_only != -42 || rx.temp_c != 23.5f ||
	     rx.level != 15.5f || rx.sym != 0.0f )
		return false;

	// -0.0f symmetric qnorm encodes cleanly as exact 0
	tx.sym = -0.0f;
	const auto wn0 = bistro::encode( tx, wire );
	if ( !wn0 )
		return false;
	RangeFixedStruct rx2{};
	const auto rn0 = bistro::decode( std::span<const uint8_t>( wire ).first( *wn0 ), rx2 );
	if ( !rn0 || std::bit_cast<uint32_t>( rx2.sym ) != 0u )
		return false;

	// Out-of-range int<min, max>, fixed NaN, qnorm NaN / bounds -> OUT_OF_RANGE
	{
		RangeFixedStruct bad = tx;
		bad.offset_u = 9;
		if ( bistro::encode( bad, wire ).error() != bistro::error::OUT_OF_RANGE )
			return false;
		bad = tx;
		bad.neg_only = -9;
		if ( bistro::encode( bad, wire ).error() != bistro::error::OUT_OF_RANGE )
			return false;
		bad = tx;
		bad.temp_c = std::numeric_limits<float>::quiet_NaN();
		if ( bistro::encode( bad, wire ).error() != bistro::error::OUT_OF_RANGE )
			return false;
		bad = tx;
		bad.sym = 2.5f;
		if ( bistro::encode( bad, wire ).error() != bistro::error::OUT_OF_RANGE )
			return false;
	}

	// Forbidden -2^(W-1) code on symmetric qnorm8<-2.0, 2.0> must return OUT_OF_RANGE
	{
		RangeFixedStruct zero_ok{};
		zero_ok.offset_u = 10;
		zero_ok.neg_only = -100;
		zero_ok.level = 10.0f;
		std::array<uint8_t, bistro::traits<RangeFixedStruct>::max_bytes> bad_wire{};
		const auto wz = bistro::encode( zero_ok, bad_wire );
		if ( !wz )
			return false;
		// Last field `sym` occupies bits 37..44 (last 8 bits before 3 padding bits). Put 0x80 at bits 37..44.
		const size_t total_bits = bistro::encoded_bits( zero_ok );
		const size_t sym_off = total_bits - 8u;
		for ( size_t i = 0; i < 8; ++i )
		{
			const size_t bp = sym_off + i;
			bad_wire[bp / 8u] &= static_cast<uint8_t>( ~( 1u << ( bp % 8u ) ) );
			if ( i == 7u )
				bad_wire[bp / 8u] |= static_cast<uint8_t>( 1u << ( bp % 8u ) );
		}
		RangeFixedStruct out{};
		const auto res = bistro::decode( std::span<const uint8_t>( bad_wire ).first( *wz ), out );
		if ( res.has_value() || res.error() != bistro::error::OUT_OF_RANGE )
			return false;
	}

	return true;
}

bool test_flags_text_clamped_truncated_sparse()
{
	TextAndClamped tx{};
	tx.sensor_flags = SensorFlags::ACTIVE | SensorFlags::ERROR;
	tx.tag_fixed = { 'A', 'B', 'C', 'D' };
	static_cast<void>( tx.label.assign( "caf\xC3\xA9" ) );
	tx.trunc_str.assign_truncated( "abcd\xE2\x82\xAC" ); // 4 + 3 = 7 -> "abcd"
	if ( tx.trunc_str.view() != "abcd" )
		return false;

	tx.code_fixed = { 'N', 'O', 'D', '1' };
	static_cast<void>( tx.short_asc.assign( "ok!" ) );
	static_cast<void>( tx.safe_asc.assign( "caf\xC3\xA9\n" ) ); // 'é' -> '?', '\n' -> '?'
	tx.safe_trunc_asc.assign_truncated( "a\nb\tc!" ); // truncated to 5 bytes "a\nb\tc" -> "a?b?c" on encode
	tx.c_u4 = 99u;      // clamps to 15
	tx.c_s4 = -99;      // clamps to -8
	tx.c_range = 3;     // clamps to 10
	tx.c_qnorm = 2.0f;  // clamps to 1.0f
	tx.c_fixed = 15.0f; // clamps to 10.0f
	tx.trunc_arr = { { 1, 2, 3 } };
	tx.trunc_bytes = { { 0xAAu, 0xBBu, 0xCCu } };
	tx.sparse_u32 = 0x123456u;
	tx.sparse_arr = { { 1, 2 } };
	tx.sparse_struct = AccelVec{ -0.5f, 0.0f, 0.5f };

	std::array<uint8_t, bistro::traits<TextAndClamped>::max_bytes> wire{};
	const auto w = bistro::encode( tx, wire );
	if ( !w || *w != bistro::encoded_size( tx ) )
		return false;

	TextAndClamped rx{};
	const auto r = bistro::decode( std::span<const uint8_t>( wire ).first( *w ), rx );
	if ( !r || *r != *w )
		return false;
	if ( rx.sensor_flags != ( SensorFlags::ACTIVE | SensorFlags::ERROR ) )
		return false;
	if ( rx.label.view() != "caf\xC3\xA9" || rx.trunc_str.view() != "abcd" )
		return false;
	if ( rx.short_asc.view() != "ok!" || rx.safe_asc.view() != "caf??" || rx.safe_trunc_asc.view() != "a?b?c" )
		return false;
	if ( rx.c_u4 != 15u || rx.c_s4 != -8 || rx.c_range != 10u || rx.c_qnorm != 1.0f || rx.c_fixed != 10.0f )
		return false;
	if ( rx.sparse_u32 != 0x123456u || rx.sparse_arr.size() != 2 || rx.sparse_struct.x >= 0.0f || rx.sparse_struct.z <= 0.0f )
		return false;

	// Truncation on raw array / bytes / trunc_str exceeding Max on encode
	{
		TextAndClamped tr{};
		tr.tag_fixed = { 'X', 'X', 'X', 'X' };
		tr.code_fixed = { 'X', 'X', 'X', 'X' };
		tr.c_range = 10u;
		tr.trunc_str.assign_truncated( "12\xE2\x82\xACz" ); // cuts to "12€" (5 bytes <= 6)
		// Also test trunc_str holding 6 bytes replaced with UTF-8 cut via manual array
		const std::array<uint8_t, 5> src_arr{ 10, 20, 30, 40, 50 };
		tr.trunc_arr.assign_truncated( src_arr );
		if ( tr.trunc_arr.size() != 3 || tr.trunc_arr[2] != 30 )
			return false;
	}

	// Sparse all-zero check
	{
		TextAndClamped sp{};
		sp.tag_fixed = { '\0', '\0', '\0', '\0' };
		sp.code_fixed = { ' ', ' ', ' ', ' ' };
		sp.c_range = 10u;
		sp.c_u4 = 0u;
		sp.sparse_u32 = 0u;
		const auto ws = bistro::encode( sp, wire );
		if ( !ws )
			return false;
		TextAndClamped sprx{};
		sprx.sparse_u32 = 999u;
		if ( !bistro::decode( std::span<const uint8_t>( wire ).first( *ws ), sprx ) || sprx.sparse_u32 != 0u )
			return false;
	}

	// Flags invalid bit on encode -> OUT_OF_RANGE
	{
		TextAndClamped bf{};
		bf.sensor_flags = static_cast<SensorFlags>( 1u << 2 ); // bit 2 undefined
		if ( bistro::encode( bf, wire ).error() != bistro::error::OUT_OF_RANGE )
			return false;
	}

	// Invalid UTF-8 in bounded string -> OUT_OF_RANGE
	{
		TextAndClamped bu{};
		bu.tag_fixed = { 'A', 'B', 'C', 'D' };
		bu.code_fixed = { 'A', 'B', 'C', 'D' };
		static_cast<void>( bu.label.assign( "\xFF\xFE" ) );
		if ( bistro::encode( bu, wire ).error() != bistro::error::OUT_OF_RANGE )
			return false;
	}

	// Non-printable ASCII without clamped -> OUT_OF_RANGE
	{
		TextAndClamped ba{};
		ba.tag_fixed = { 'A', 'B', 'C', 'D' };
		ba.code_fixed = { 'A', 'B', 'C', 'D' };
		static_cast<void>( ba.short_asc.assign( "hi\n" ) );
		if ( bistro::encode( ba, wire ).error() != bistro::error::OUT_OF_RANGE )
			return false;
	}

	return true;
}

bool test_reserved_align_and_permissive_decode()
{
	// AlignStruct: head(3b) + reserved 2 (2b) + align 8 (3b) + aligned_byte(8b) = 16b (2B)
	{
		AlignStruct as{};
		as.head = 0b101u;
		as.aligned_byte = 0xC3u;
		if ( bistro::encoded_bits( as ) != 16 || bistro::encoded_size( as ) != 2 )
			return false;
		std::array<uint8_t, 4> wire{};
		const auto w = bistro::encode( as, wire );
		if ( !w || *w != 2 || wire[0] != 0x05u || wire[1] != 0xC3u )
			return false;
		AlignStruct rx{};
		const auto r = bistro::decode( std::span<const uint8_t>( wire ).first( *w ), rx );
		if ( !r || *r != 2 || !( rx == as ) )
			return false;

		// Non-zero reserved bit (bit 3) -> INVALID_PADDING
		std::array<uint8_t, 2> bad_res{ 0x0Du, 0xC3u };
		if ( bistro::decode( bad_res, rx ).error() != bistro::error::INVALID_PADDING )
			return false;

		// Non-zero align bit (bit 7) -> INVALID_PADDING
		std::array<uint8_t, 2> bad_aln{ 0x85u, 0xC3u };
		if ( bistro::decode( bad_aln, rx ).error() != bistro::error::INVALID_PADDING )
			return false;
	}

	// AlignMessage bit_pos-aware Mode 0 vs Mode 1 selection:
	// Case A: a==0, aligned_val!=0, tail!=0 -> Mode 0 = 40b (hdr 1 + b 1 + a 8 = 10 -> align16 pads 6 -> 16 + 16 + 3 + 5 = 40),
	// Mode 1 = 40b (hdr 1 + mask 3 + b 1 = 5 -> align16 pads 11 -> 16 + 16 + 3 + 5 = 40). Not strictly shorter -> Mode 0!
	{
		AlignMessage am{};
		am.b = true;
		am.a = 0;
		am.aligned_val = 0x1234u;
		am.tail = 17;
		if ( bistro::encoded_bits( am ) != 40 )
			return false;
		std::array<uint8_t, bistro::traits<AlignMessage>::max_bytes> wire{};
		const auto w = bistro::encode( am, wire );
		if ( !w || *w != 5 || ( wire[0] & 1u ) != 0u ) // Must pick Mode 0!
			return false;
		AlignMessage rx{};
		const auto r = bistro::decode( std::span<const uint8_t>( wire ).first( *w ), rx );
		if ( !r || *r != 5 || !( rx == am ) )
			return false;
	}

	// Case B: a==0, aligned_val==0, tail==0 -> Mode 1 is 19b (< 40b), picks Mode 1!
	{
		AlignMessage am{};
		am.b = true;
		std::array<uint8_t, bistro::traits<AlignMessage>::max_bytes> wire{};
		if ( bistro::encoded_bits( am ) != 19 || bistro::encoded_size( am ) != 3 )
			return false;
		const auto w = bistro::encode( am, wire );
		if ( !w || *w != 3 || ( wire[0] & 1u ) != 1u )
			return false;
		AlignMessage rx{};
		rx.aligned_val = 999u;
		rx.a = 7;
		rx.tail = 3;
		rx.b = false;
		const auto r = bistro::decode( std::span<const uint8_t>( wire ).first( *w ), rx );
		if ( !r || *r != 3 || !( rx == am ) )
			return false;
	}

	// Permissive Mode 0 decode: BootloaderCommand with param==0 manually encoded in Mode 0 -> still decodes!
	{
		// Mode 0: hdr=0 (1b), request_id=5 (6b), failed=false (1b), cmd=VERSION(3) (3b), param=0 (8b) = 19b = 3B
		bistro::bit_writer bw_buf_unused{ std::span<uint8_t>{} };
		(void)bw_buf_unused;
		std::array<uint8_t, 3> manual{};
		bistro::bit_writer w( manual );
		static_cast<void>( w.write_bits( 0u, 1 ) );  // hdr=0 (Mode 0)
		static_cast<void>( w.write_ubits( 5u, 6 ) ); // request_id
		static_cast<void>( w.write_bool( false ) );  // failed
		static_cast<void>( w.write_ubits( 3u, 3 ) ); // Command::VERSION
		static_cast<void>( w.write_ubits( 0u, 8 ) ); // param = 0
		const auto fin = w.finish();
		if ( !fin || *fin != 3 )
			return false;
		BootloaderCommand rx{};
		const auto dec = bistro::decode( manual, rx );
		if ( !dec || *dec != 3 || rx.request_id != 5 || rx.cmd != Command::VERSION || rx.param != 0 )
			return false;
	}

	// Sparse element arrays, fixed sparse, optional+sparse, sparse uint8 (no bulk byte bypass)
	{
		SparseStruct ss{};
		ss.rssi_hist = { { 0, 0, 0, 0, 0, 5, 8, 11 } };
		// 5b len + 5 * 1b + 3 * (1b + 7b) = 34 bits = 5 bytes
		if ( bistro::encoded_bits( ss ) != 34 || bistro::encoded_size( ss ) != 5 )
			return false;
		std::array<uint8_t, bistro::traits<SparseStruct>::max_bytes> swire{};
		const auto sw = bistro::encode( ss, swire );
		if ( !sw || *sw != 5 )
			return false;
		SparseStruct srx{};
		const auto sr = bistro::decode( std::span<const uint8_t>( swire ).first( *sw ), srx );
		if ( !sr || *sr != 5 || !( srx == ss ) )
			return false;

		SparseShowcase sm{};
		sm.rssi_hist = { { 0, 0, 0, 0, 0, 5, 8, 11 } };
		sm.fixed_sparse = { 0, 5, 0, 0 };
		sm.opt_sparse = bistro::repeated<uint8_t, 4>{ { 0, 7 } };
		sm.sparse_bytes_arr = { { 0, 0x42u, 0 } };
		sm.scalar_sparse = 300;
		// Decode into dirty target to verify sparse=0 resets array elements properly
		std::array<uint8_t, bistro::traits<SparseShowcase>::max_bytes> mwire{};
		const auto mw = bistro::encode( sm, mwire );
		if ( !mw || *mw != bistro::encoded_size( sm ) )
			return false;
		SparseShowcase sm_rx{};
		sm_rx.fixed_sparse = { 9, 9, 9, 9 };
		const auto mr = bistro::decode( std::span<const uint8_t>( mwire ).first( *mw ), sm_rx );
		if ( !mr || *mr != *mw || !( sm_rx == sm ) )
			return false;

		// Mode 1 suppresses all-zero fixed_sparse (4 zero bits) & empty bounded sparse arrays
		SparseShowcase sz{};
		sz.rssi_hist = { { 0, 0, 0, 0, 0, 5, 8, 11 } };
		// Mode 0 = 44b vs Mode 1 = 1(hdr) + 3(mask) + 33(rssi_hist len-1) + 1(opt=None) + 1(scalar=0) = 39b
		if ( bistro::encoded_bits( sz ) != 39 )
			return false;
	}

	return true;
}

} // namespace

int main()
{
	return ( test_bootloader_golden_bytes() && test_device_status_and_quantized_zero() &&
	         test_unmasked_and_m1_messages() && test_union_packet_and_match() &&
	         test_empty_and_single_variant() && test_kitchen_sink_compound_and_errors() &&
	         test_range_fixed_and_qnorm() && test_flags_text_clamped_truncated_sparse() &&
	         test_reserved_align_and_permissive_decode() )
	         ? 0
	         : 1;
}
