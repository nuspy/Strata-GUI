// src/ngram/ple_reader_test.cpp - plan v0.3 P2: the direct SSD row reader against ground truth.
//
//   ple_reader_test --selftest [--dir D]        synthetic table file; CPU and disk only, no model, no GPU (also
//                                               --ple-ram: its budget, the CLOCK cache, the RAM table racing reads)
//   ple_reader_test --gguf SHARD2 [--rows N]    the real table: Direct vs Mmap bytes for N random rows (+ the
//                                               16 rows of every token in --tokens FILE), with read latencies
//
// Every row the synthetic table holds encodes its own index, so a wrong offset, a straddle mishandled or a
// dedup slot mixed up shows as a mismatch rather than as plausible data.
#include "strata/kernels/ngram.hpp"
#include "strata/ngram/ple_reader.hpp"
#include "strata/platform/direct_file.hpp"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <random>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace ng = strata::ngram;
namespace k = strata::kernels;
using strata::platform::now_us;

namespace {

int g_fail = 0;
#define CHECK(c, ...)                                            \
    do {                                                         \
        if (!(c)) {                                              \
            std::fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__); \
            std::fprintf(stderr, __VA_ARGS__);                   \
            std::fprintf(stderr, "\n");                          \
            ++g_fail;                                            \
        }                                                        \
    } while (0)

constexpr uint64_t HEADER = 192;   // the real shard's data offset, so rows are misaligned the same way

void expected_row(uint32_t row, uint32_t rb, uint8_t* out) {
    for (uint32_t b = 0; b < rb; ++b) out[b] = (uint8_t) ((row * 2654435761u + b * 97u) >> 7);
    std::memcpy(out, &row, 4);
}

bool make_table(const std::string& path, uint32_t rows, uint32_t rb) {
    std::ofstream f(path, std::ios::binary);
    std::vector<uint8_t> head(HEADER, 0xAB);
    f.write((const char*) head.data(), (std::streamsize) head.size());
    std::vector<uint8_t> r(rb);
    for (uint32_t i = 0; i < rows; ++i) {
        expected_row(i, rb, r.data());
        f.write((const char*) r.data(), rb);
    }
    return (bool) f;
}

bool check_rows(ng::PleReader& rd, const std::vector<uint32_t>& rows, uint32_t n_rows, uint32_t rb, const char* what) {
    std::vector<uint8_t> out(rows.size() * rb, 0xCC);
    std::string err;
    const auto t = rd.issue(rows.data(), rows.size(), out.data());
    if (!rd.collect(t, err)) { CHECK(false, "%s: collect failed: %s", what, err.c_str()); return false; }
    std::vector<uint8_t> want(rb);
    for (size_t i = 0; i < rows.size(); ++i) {
        if (rows[i] >= n_rows) std::memset(want.data(), 0, rb);
        else expected_row(rows[i], rb, want.data());
        if (std::memcmp(want.data(), &out[i * rb], rb) != 0) {
            CHECK(false, "%s: row %u (index %zu) differs", what, rows[i], i);
            return false;
        }
    }
    return true;
}

/// THE BF16 TABLE, and the claim it rests on.  A bfloat16 is literally the top half of a float32, so widening
/// one is a shift: exact for every value, normal or not, with no rounding to hide behind.  These patterns are
/// the ones a lossy path would break on - the subnormals and the NaN/inf encodings a saturating cast to FP8
/// would collapse - so a table that came back through the FP8 route would not reproduce all of them.
void bf16_widening_is_exact() {
    const uint16_t bits[] = {0x0000, 0x8000, 0x3f80, 0xbf80, 0x7f7f, 0xff7f,  // 0, -0, 1, -1, max, -max
                             0x0001, 0x8001, 0x007f, 0x7f80, 0xff80,          // smallest subnormals, +-inf
                             0x7fc0, 0x7f81, 0x4049, 0xc249, 0x3c75};        // NaN, signalling NaN, 3.14, -3.14
    for (uint16_t b : bits) {
        uint8_t row[2 * k::PLE_HEAD_DIM];
        std::memset(row, 0, sizeof row);
        row[0] = (uint8_t) b;                       // little-endian: the low byte first
        row[1] = (uint8_t) (b >> 8);
        float out[k::PLE_HEAD_DIM];
        k::bf16_dequant_row(row, out);
        uint32_t want = (uint32_t) b << 16, got;
        std::memcpy(&got, &out[0], sizeof got);
        CHECK(got == want, "bf16 0x%04x widened to 0x%08x, not 0x%08x", b, got, want);
        bool tail_zero = true;                      // one element under test must not have shifted the rest
        for (int j = 1; j < k::PLE_HEAD_DIM; ++j) tail_zero = tail_zero && out[j] == 0.0f;
        CHECK(tail_zero, "bf16 0x%04x: the rest of the row is not zero", b);
    }
}

/// EVERY FORMAT OF THE TABLE, END TO END (table-driven: one entry in `k::ple_formats()` is one run here). A minimal
/// PLE-only GGUF holds `rows` rows of that format's row size, each filled with bytes that encode the row, and both I/O
/// modes must return exactly what the format's own dequantizer makes of those bytes - so the row width, the offset
/// and the type lookup all have to be right for every format, not only for IQ4_NL.
uint32_t gguf_type_id(const char* name) {
    static const struct { const char* name; uint32_t id; } ids[] = {
        {"IQ4_NL", 20}, {"Q4_0", 2}, {"Q4_1", 3}, {"Q5_0", 6}, {"Q5_1", 7}, {"Q8_0", 8}, {"BF16", 30}, {"F8_E4M3", 24}};
    for (const auto& e : ids)
        if (std::strcmp(e.name, name) == 0) return e.id;
    return 0xFFFFFFFFu;
}

// `claimed_rows` is the row count the header states; `rows` rows are actually written (equal unless a test lies)
std::string write_format_table(const std::string& dir, const k::PleFormatInfo& f, uint32_t rows, uint64_t claimed_rows = 0) {
    const std::string path = dir + "/ple_format_selftest.gguf";
    std::ofstream out(path, std::ios::binary);
    if (!out) { std::fprintf(stderr, "cannot write %s\n", path.c_str()); return {}; }
    const auto le = [](auto value, int bytes) {
        std::string s((size_t) bytes, '\0');
        for (int i = 0; i < bytes; ++i) s[(size_t) i] = (char) ((value >> (8 * i)) & 0xff);
        return s;
    };
    const auto str = [&](const char* s) { return le((uint64_t) std::strlen(s), 8) + std::string(s); };
    const uint64_t n_kv = f.needs_scale ? 3 : 1;
    std::string head = "GGUF" + le(3u, 4) + le(1ull, 8) + le(n_kv, 8);
    head += str("general.architecture") + le(8u, 4) + str("strata-ple");
    if (f.needs_scale) {
        const float scale = 0.75f;
        uint32_t sb;
        std::memcpy(&sb, &scale, 4);
        head += str("strata.ple.format") + le(8u, 4) + str("f8_e4m3");
        head += str("strata.ple.scale") + le(6u, 4) + le(sb, 4);       // 6 = FLOAT32
    }
    head += str("per_layer_token_embd.weight") + le(2u, 4);
    head += le((uint64_t) k::PLE_HEAD_DIM, 8) + le(claimed_rows != 0 ? claimed_rows : (uint64_t) rows, 8);
    head += le(gguf_type_id(f.name), 4) + le(0ull, 8);
    while (head.size() % 32) head += '\0';
    out.write(head.data(), (std::streamsize) head.size());
    std::vector<uint8_t> r(f.row_bytes);
    for (uint32_t i = 0; i < rows; ++i) {
        expected_row(i, f.row_bytes, r.data());
        out.write((const char*) r.data(), (std::streamsize) f.row_bytes);
    }
    out.close();
    return out ? path : std::string();
}

void format_round_trip(const std::string& dir, const k::PleFormatInfo& f, uint32_t rows) {
    CHECK(gguf_type_id(f.name) != 0xFFFFFFFFu, "%s: no GGUF type id in this test", f.name);
    CHECK(f.row_bytes > 0 && f.row_bytes <= (uint32_t) k::PLE_ROW_BYTES_MAX, "%s: row_bytes %u out of range", f.name, f.row_bytes);
    const std::string path = write_format_table(dir, f, rows);
    if (path.empty()) { CHECK(false, "%s: no table was written", f.name); return; }
    std::mt19937 rng(13);
    std::vector<uint32_t> want(rows);
    for (uint32_t i = 0; i < rows; ++i) want[i] = rng() % rows;
    want[0] = 0;
    want[1] = rows - 1;
    // the mapped reads are the reference every RAM tier must equal bit for bit
    k::PleTable mapped;
    {
        std::string err;
        k::PleIoOptions io;
        io.mode = k::PleIo::Mmap;
        CHECK(mapped.open(path, err, io), "%s: open mapped: %s", f.name, err.c_str());
    }
    // direct; mapped; direct behind a --ple-ram row cache (bytes, CLOCK); direct behind the whole table in RAM
    enum Arm { kDirect, kMmap, kRamCache, kRamFull };
    for (Arm arm : {kDirect, kMmap, kRamCache, kRamFull}) {
        const k::PleIo mode = arm == kMmap ? k::PleIo::Mmap : k::PleIo::Direct;
        const char* name = arm == kDirect ? "direct" : arm == kMmap ? "mmap" : arm == kRamCache ? "ram cache" : "ram full";
        k::PleTable t;
        std::string err;
        k::PleIoOptions io;
        io.mode = mode;
        io.max_inflight = 8;
        io.cache_rows = 0;
        CHECK(t.open(path, err, io), "%s: open in %s mode: %s", f.name, name, err.c_str());
        if (g_fail) break;
        if (arm == kRamCache || arm == kRamFull) {
            ng::PleRamDecision d;
            d.kind = arm == kRamCache ? ng::PleRamDecision::Kind::Cache : ng::PleRamDecision::Kind::Full;
            d.bytes = arm == kRamCache ? (64ull << 20) : t.ram_full_bytes();
            std::string note;
            CHECK(t.attach_ram(d, note, 0, false), "%s: %s: attach_ram: %s", f.name, name, note.c_str());
            if (arm == kRamFull) {
                CHECK(t.reader() && t.reader()->ram_table() && t.reader()->ram_table()->wait(30), "%s: the RAM table never filled",
                      f.name);
            } else {
                for (uint32_t r : want) {   // fill the cache, so the comparison below reads it
                    float tmp[k::PLE_HEAD_DIM];
                    t.read_row(r, tmp);
                }
            }
            if (g_fail) break;
        }
        float mref[k::PLE_HEAD_DIM];
        for (uint32_t r : want) {
            float got[k::PLE_HEAD_DIM];
            t.read_row(r, got);
            mapped.read_row(r, mref);
            if (std::memcmp(got, mref, sizeof got) != 0) {
                CHECK(false, "%s: %s: row %u differs from the mapped read", f.name, name, r);
                break;
            }
        }
        if (arm == kRamCache || arm == kRamFull) {
            const ng::ReaderStats s = t.reader()->snapshot();
            CHECK((arm == kRamFull ? s.ram_hits : s.cache_hits) >= rows, "%s: %s: only %llu RAM-table and %llu cache hits",
                  f.name, name, (unsigned long long) s.ram_hits, (unsigned long long) s.cache_hits);
        }
        CHECK(std::strcmp(t.format(), f.name) == 0, "%s: format() says \"%s\"", f.name, t.format());
        CHECK(t.rows() == rows, "%s: rows %llu, not %u", f.name, (unsigned long long) t.rows(), rows);
        std::vector<uint8_t> raw(f.row_bytes);
        float got[k::PLE_HEAD_DIM], ref[k::PLE_HEAD_DIM];
        for (uint32_t r : want) {
            t.read_row(r, got);
            expected_row(r, f.row_bytes, raw.data());
            f.dequant(raw.data(), f.needs_scale ? 0.75f : 1.0f, ref);
            if (std::memcmp(got, ref, sizeof got) != 0) {
                CHECK(false, "%s: %s: row %u differs from the format's own dequantizer", f.name, name, r);
                break;
            }
        }
        // the 16-row path a token takes, one batch
        float tok[16 * k::PLE_HEAD_DIM];
        uint32_t rows16[16];
        for (int h = 0; h < 16; ++h) rows16[h] = want[(size_t) h + 2];
        t.gather(rows16, tok);
        for (int h = 0; h < 16; ++h) {
            expected_row(rows16[h], f.row_bytes, raw.data());
            f.dequant(raw.data(), f.needs_scale ? 0.75f : 1.0f, ref);
            CHECK(std::memcmp(tok + (size_t) h * k::PLE_HEAD_DIM, ref, sizeof ref) == 0, "%s: %s: gather head %d differs", f.name, name, h);
        }
        // a prompt chunk: gather_batch over more rows than one prefetch window (4096), one of them past the table's end
        {
            const size_t nt = 700, nr = nt * 16;     // 11200 rows, three windows
            std::vector<uint32_t> br(nr);
            for (size_t i = 0; i < nr; ++i) br[i] = want[i % want.size()];
            if (mode == k::PleIo::Mmap) br[5000] = rows + 7;   // out of range (mapped): zeros, as read_row gives
            std::vector<float> bo(nr * k::PLE_HEAD_DIM);
            std::string e2;
            CHECK(t.gather_batch(br.data(), nt, bo.data(), e2), "%s: %s: gather_batch: %s", f.name, name, e2.c_str());
            size_t bad = 0;
            for (size_t i = 0; i < nr && !g_fail; ++i) {
                if (br[i] >= rows) {
                    for (int d = 0; d < k::PLE_HEAD_DIM; ++d) bad += bo[i * k::PLE_HEAD_DIM + d] != 0.0f;
                    continue;
                }
                expected_row(br[i], f.row_bytes, raw.data());
                f.dequant(raw.data(), f.needs_scale ? 0.75f : 1.0f, ref);
                bad += std::memcmp(bo.data() + i * k::PLE_HEAD_DIM, ref, sizeof ref) != 0;
            }
            CHECK(bad == 0, "%s: %s: gather_batch differs in %zu rows", f.name, name, bad);
        }
    }
    mapped.close();                                // a mapped file cannot be deleted on Windows
    std::filesystem::remove(path);
}

/// A table whose header does not match the file is refused with a message, never read past its end (#865): one row
/// short, one row long (a single-tensor shard must be filled exactly), and a row count that wraps the 64-bit size.
void bad_sizes_are_refused(const std::string& dir) {
    for (int i = 0; i < k::ple_format_count(); ++i) {
        const k::PleFormatInfo& f = k::ple_formats()[i];
        struct { const char* what; uint32_t rows; uint64_t claimed; } cases[] = {
            {"claims one row more than the file holds", 500, 501},
            {"claims one row less than the file holds", 500, 499},
            {"claims a row count that wraps 2^64", 8, (uint64_t) 0x4000000000000000ull / 3 * 2},
        };
        for (const auto& c : cases) {
            const std::string path = write_format_table(dir, f, c.rows, c.claimed);
            if (path.empty()) { CHECK(false, "%s: no table was written", f.name); continue; }
            for (k::PleIo mode : {k::PleIo::Direct, k::PleIo::Mmap}) {
                k::PleTable t;
                std::string err;
                k::PleIoOptions io;
                io.mode = mode;
                io.cache_rows = 0;
                CHECK(!t.open(path, err, io), "%s: a table that %s was accepted", f.name, c.what);
                CHECK(!err.empty(), "%s: refused without a message (%s)", f.name, c.what);
                CHECK(!t.is_open(), "%s: left open after refusing (%s)", f.name, c.what);
            }
            std::filesystem::remove(path);
        }
    }
}

// #2622 (reported by @hotschmoe): gather_batch matched the prefetched tokens by position, so a prefetch of A..F
// gathered as D,E,F,A,B,C (or A gathered as A,A,A) issued a second ticket for rows that were already in flight.
// Every case: the bytes equal the mapped reader's, and the requested-row counter says how many rows were re-read.
void prefetched_keys_are_reused(const std::string& dir) {
    const k::PleFormatInfo* fmt = nullptr;
    for (int i = 0; i < k::ple_format_count(); ++i)
        if (std::string(k::ple_formats()[i].name) == "IQ4_NL") fmt = &k::ple_formats()[i];
    if (fmt == nullptr) { CHECK(false, "no IQ4_NL format"); return; }
    const std::string path = write_format_table(dir, *fmt, 4096);
    if (path.empty()) { CHECK(false, "cannot write the prefetch table"); return; }
    struct Case { const char* name; std::vector<int> pre, want; uint64_t extra_rows; };
    std::vector<int> seventeen;
    for (int i = 0; i < 17; ++i) seventeen.push_back(i);
    const std::vector<Case> cases = {
        {"ordered", {0, 1}, {0, 1}, 0},
        {"permutation", {0, 1, 2, 3, 4, 5}, {3, 4, 5, 0, 1, 2}, 0},
        {"subset", {0, 1, 2, 3, 4, 5}, {4, 1}, 0},
        {"duplicates", {0}, {0, 0, 0}, 0},
        {"duplicate prefetch", {0, 0, 1}, {0, 1}, 0},
        {"missing key", {0, 1}, {0, 2}, 32},
        {"extra prefetch", {0, 1, 2}, {1}, 0},
        {"none", {0}, {}, 0},
        {"over the window", {0, 1}, seventeen, 17u * k::PLE_N_HEADS},
        {"window overflow", seventeen, {16}, 0},
    };
    const auto keys = [](const std::vector<int>& ids) {
        std::vector<uint32_t> r;
        for (int id : ids) for (int h = 0; h < k::PLE_N_HEADS; ++h) r.push_back((uint32_t) (id * 32 + h));
        return r;
    };
    const auto requests = [](const k::PleTable& t) {
        unsigned long long n = 0;
        const std::string s = t.io_report();
        return std::sscanf(s.c_str(), "ple io: %llu rows", &n) == 1 ? (uint64_t) n : ~0ull;
    };
    const size_t tok = (size_t) k::PLE_N_HEADS * k::PLE_HEAD_DIM;
    std::vector<std::vector<float>> refs(cases.size());
    {
        k::PleTable mapped;
        k::PleIoOptions mio;
        mio.mode = k::PleIo::Mmap;
        std::string err;
        if (!mapped.open(path, err, mio)) { CHECK(false, "mapped open: %s", err.c_str()); return; }
        for (size_t c = 0; c < cases.size(); ++c) {
            const auto r = keys(cases[c].want);
            refs[c].resize(cases[c].want.size() * tok);
            CHECK(mapped.gather_batch(r.data(), cases[c].want.size(), refs[c].data(), err), "mapped gather: %s", err.c_str());
        }
    }
    for (uint64_t cache : {uint64_t(0), uint64_t(256)}) for (bool worker : {false, true}) {
        for (size_t c = 0; c < cases.size(); ++c) {
            k::PleTable t;
            k::PleIoOptions io;
            io.mode = k::PleIo::Direct;
            io.cache_rows = cache;
            io.io_thread = worker;
            io.max_inflight = 8;
            io.keepalive_ms = 0;
            std::string err;
            if (!t.open(path, err, io)) { CHECK(false, "direct open: %s", err.c_str()); return; }
            const auto pr = keys(cases[c].pre), wr = keys(cases[c].want);
            for (size_t i = 0; i < cases[c].pre.size(); ++i) t.prefetch_rows(pr.data() + i * k::PLE_N_HEADS);
            const uint64_t rq = requests(t), by = t.bytes_read();
            const float sentinel = -12345.5f;
            std::vector<float> out(refs[c].size() + 2, sentinel);
            const bool ok = t.gather_batch(wr.data(), cases[c].want.size(), out.data() + 1, err);
            CHECK(ok, "%s (cache %llu worker %d): %s", cases[c].name, (unsigned long long) cache, (int) worker, err.c_str());
            CHECK(requests(t) - rq == cases[c].extra_rows, "%s (cache %llu worker %d): %llu rows re-requested, want %llu",
                  cases[c].name, (unsigned long long) cache, (int) worker, (unsigned long long) (requests(t) - rq),
                  (unsigned long long) cases[c].extra_rows);
            CHECK(t.bytes_read() - by == cases[c].want.size() * k::PLE_N_HEADS * fmt->row_bytes, "%s: bytes_read", cases[c].name);
            CHECK(refs[c].empty() || std::memcmp(out.data() + 1, refs[c].data(), refs[c].size() * sizeof(float)) == 0,
                  "%s (cache %llu worker %d): bytes differ from the mapped reader", cases[c].name, (unsigned long long) cache, (int) worker);
            CHECK(out.front() == sentinel && out.back() == sentinel, "%s: wrote outside the output", cases[c].name);
        }
    }
    if (g_fail == 0) std::printf("ple prefetched-key reuse (reordered, duplicated, subset), Direct vs Mmap bytes: OK\n");
}

void all_formats_round_trip(const std::string& dir) {
    bf16_widening_is_exact();                      // BF16's own claim: a shift, exact for every pattern
    bad_sizes_are_refused(dir);
    prefetched_keys_are_reused(dir);
    CHECK(k::ple_format_count() > 0, "no formats");
    for (int i = 0; i < k::ple_format_count(); ++i) {
        const k::PleFormatInfo& f = k::ple_formats()[i];
        CHECK((int) f.id == i, "%s: the table is not in PleFormat order", f.name);
        CHECK(k::ple_format_for_type(f.gguf_type) == &f, "%s: type lookup", f.name);
        format_round_trip(dir, f, 2000);
    }
    CHECK(k::ple_format_for_type("Q6_K") == nullptr, "Q6_K must not be a PLE format");
    if (g_fail == 0) {
        std::printf("ple formats, both readers and the RAM tiers vs the mapped reads and their dequantizers:");
        for (int i = 0; i < k::ple_format_count(); ++i) std::printf(" %s", k::ple_formats()[i].name);
        std::printf(": OK\n");
    }
}

// ------------------------------------------------------------------------------------------------ --ple-ram
/// The option's text, and the budget: what auto picks, what an explicit size that does not fit is lowered to.
void ple_ram_budget() {
    using M = ng::PleRamRequest::Mode;
    using K = ng::PleRamDecision::Kind;
    const uint64_t G = 1ull << 30;
    struct { const char* text; bool ok; M mode; uint64_t bytes; } parse[] = {
        {"off", true, M::Off, 0}, {"AUTO", true, M::Auto, 0}, {"full", true, M::Full, 0}, {"4GiB", true, M::Bytes, 4 * G},
        {"0.5GiB", true, M::Bytes, G / 2}, {"16", true, M::Bytes, 16 * G}, {"2G", true, M::Bytes, 2 * G},
        {"512MiB", true, M::Bytes, G / 2}, {" 8 GiB ", true, M::Bytes, 8 * G}, {"x", false, M::Off, 0},
        {"-1", false, M::Off, 0}, {"0.01GiB", false, M::Off, 0}, {"5000GiB", false, M::Off, 0}, {"4TB", false, M::Off, 0},
        {"", false, M::Off, 0}};
    for (const auto& c : parse) {
        ng::PleRamRequest r;
        std::string err;
        const bool ok = ng::parse_ple_ram(c.text, r, err);
        CHECK(ok == c.ok, "parse_ple_ram(\"%s\") %s", c.text, ok ? "accepted" : err.c_str());
        if (ok && c.ok) CHECK(r.mode == c.mode && r.bytes == c.bytes, "parse_ple_ram(\"%s\"): mode %d bytes %llu", c.text,
                              (int) r.mode, (unsigned long long) r.bytes);
        if (!ok) CHECK(!err.empty(), "parse_ple_ram(\"%s\") refused without a message", c.text);
    }
    // the real table: 320,001,536 rows of 90 B at offset 192 (26.8 GiB), on a 128 GiB PC
    const uint64_t full = ng::ple_ram_full_bytes(192, 320001536ull * 90);
    CHECK(full % 4096 == 0 && full >= 320001536ull * 90 + 192 && full < 320001536ull * 90 + 192 + 4096, "full bytes %llu",
          (unsigned long long) full);
    const auto budget = [&](double avail_gib, double commit_gib = -1, double limit_gib = 0) {
        ng::PleRamBudget b;
        b.total_phys = 128 * G;
        b.avail_phys = (uint64_t) (avail_gib * (double) G);
        b.commit_avail = commit_gib < 0 ? ~0ull : (uint64_t) (commit_gib * (double) G);
        b.commit_limit = (uint64_t) (limit_gib * (double) G);
        b.planned = G;
        return b;
    };
    const auto req = [](M m, uint64_t bytes = 0) { ng::PleRamRequest r; r.mode = m; r.bytes = bytes; return r; };
    struct Case { const char* what; ng::PleRamRequest r; ng::PleRamBudget b; K kind; uint64_t bytes; bool down; };
    const Case cases[] = {
        // room = avail - 19.2 GiB (15% of 128) - 1 GiB planned
        {"auto, 100 GiB available", req(M::Auto), budget(100), K::Full, full, false},
        {"auto, 40 GiB available", req(M::Auto), budget(40), K::Cache, 16 * G, false},
        {"auto, 30 GiB available", req(M::Auto), budget(30), K::Cache, 8 * G, false},
        {"auto, 22 GiB available", req(M::Auto), budget(22), K::Cache, G / 2, false},
        {"auto, 20 GiB available", req(M::Auto), budget(20), K::Off, 0, false},
        // the same 15% (19.2 GiB) + planned is kept free in the commit headroom too: 30 - 20.2 = 9.8 -> 8 GiB
        {"auto, the commit headroom decides", req(M::Auto), budget(100, 30), K::Cache, 8 * G, false},
        // 12/10/2026 on the 14900K: 46.3 GiB available but only 20.4 GiB of commit left -> no tier (was 16 GiB)
        {"auto, commit nearly full", req(M::Auto), budget(46.3, 20.4), K::Off, 0, false},
        // with the commit limit known (143.6 GiB here) its 15% (21.5 GiB) is kept free: 30 - 21.5 - 1 = 7.5 -> 4 GiB
        {"auto, 15% of the commit limit", req(M::Auto), budget(100, 30, 143.6), K::Cache, 4 * G, false},
        {"full, fits", req(M::Full), budget(60), K::Full, full, false},
        {"full, lowered", req(M::Full), budget(40), K::Cache, 16 * G, true},
        {"4 GiB, fits", req(M::Bytes, 4 * G), budget(30), K::Cache, 4 * G, false},
        {"4 GiB, lowered", req(M::Bytes, 4 * G), budget(23.5), K::Cache, 2 * G, true},
        {"3 GiB, lowered to the next rung", req(M::Bytes, 3 * G), budget(22.5), K::Cache, 2 * G, true},
        {"0.5 GiB, nothing fits", req(M::Bytes, G / 2), budget(20.5), K::Off, 0, true},
        {"64 GiB is the whole table", req(M::Bytes, 64 * G), budget(100), K::Full, full, false},
        {"off stays off", req(M::Off), budget(120), K::Off, 0, false},
    };
    for (const Case& c : cases) {
        const ng::PleRamDecision d = ng::choose_ple_ram(c.r, full, 90, c.b);
        CHECK(d.kind == c.kind && d.bytes == c.bytes && d.downgraded == c.down,
              "%s: kind %d bytes %llu downgraded %d (%s)", c.what, (int) d.kind, (unsigned long long) d.bytes, (int) d.downgraded,
              d.why.c_str());
        CHECK(d.kind == K::Off || d.bytes <= ng::ple_ram_room(c.b), "%s: %llu bytes over the room", c.what,
              (unsigned long long) d.bytes);
        CHECK(!d.why.empty(), "%s: no reason given", c.what);
    }
    {   // a table smaller than the ladder: no cache as big as the table is offered
        ng::PleRamBudget b = budget(100);
        const ng::PleRamDecision d = ng::choose_ple_ram(req(M::Auto), G, 90, b);
        CHECK(d.kind == K::Full && d.bytes == G, "a 1 GiB table: kind %d", (int) d.kind);
        b = budget(20.2 + 0.9);   // room 0.9 GiB: no full table, the 0.5 GiB rung
        const ng::PleRamDecision e = ng::choose_ple_ram(req(M::Auto), G, 90, b);
        CHECK(e.kind == K::Cache && e.bytes == G / 2, "a 1 GiB table, 0.9 GiB room: kind %d bytes %llu", (int) e.kind,
              (unsigned long long) e.bytes);
    }
    CHECK(ng::clock_cache_bytes_per_row(90) == 94.5, "bytes per 90-byte row: %.2f", ng::clock_cache_bytes_per_row(90));
    if (g_fail == 0) std::printf("ple ram: option, budget and downgrades: OK\n");
}

/// The CLOCK row cache: bytes in = bytes out, bounded, sized in bytes, and a hot row survives a scan of cold ones.
void clock_cache() {
    std::string note;
    {   // one set of 8 ways
        ng::ClockRowCache c;
        CHECK(c.init_rows(8, 90, false, note) && c.capacity() == 8, "one set: capacity %llu", (unsigned long long) c.capacity());
        std::vector<uint8_t> row(90), want(90);
        for (uint32_t r = 0; r < 8; ++r) { expected_row(r, 90, row.data()); c.insert(r, row.data()); }
        CHECK(c.size() == 8, "one set: size %llu", (unsigned long long) c.size());
        for (int pass = 0; pass < 2; ++pass)
            for (uint32_t r = 0; r < 4; ++r) {
                const uint8_t* p = c.lookup(r);
                expected_row(r, 90, want.data());
                CHECK(p != nullptr && std::memcmp(p, want.data(), 90) == 0, "one set: row %u", r);
            }
        for (uint32_t r = 100; r < 104; ++r) { expected_row(r, 90, row.data()); c.insert(r, row.data()); }
        for (uint32_t r = 0; r < 4; ++r) CHECK(c.contains(r), "CLOCK evicted the hot row %u (round-robin would have)", r);
        for (uint32_t r = 4; r < 8; ++r) CHECK(!c.contains(r), "CLOCK kept the cold row %u", r);
        for (uint32_t r = 100; r < 104; ++r) {
            const uint8_t* p = c.lookup(r);
            expected_row(r, 90, want.data());
            CHECK(p != nullptr && std::memcmp(p, want.data(), 90) == 0, "one set: new row %u", r);
        }
        CHECK(c.size() == 8 && c.lookup(4) == nullptr, "one set after the scan");
    }
    for (uint32_t rb : {90u, 110u, 160u, 320u}) {   // sized in bytes, many sets, random traffic
        ng::ClockRowCache c;
        const uint64_t bytes = 1ull << 20;
        CHECK(c.init_bytes(bytes, rb, rb == 90, note), "init_bytes(%u): %s", rb, note.c_str());   // locked once
        CHECK(c.bytes() <= bytes && c.bytes() + (8ull * 4 + 4 + 8ull * rb) > bytes, "rb %u: %llu bytes for a 1 MiB cache", rb,
              (unsigned long long) c.bytes());
        CHECK(c.capacity() == bytes / (8ull * 4 + 4 + 8ull * rb) * 8, "rb %u: capacity %llu", rb, (unsigned long long) c.capacity());
        std::mt19937 rng(rb);
        std::vector<uint8_t> row(rb), want(rb);
        uint64_t hits = 0;
        for (int i = 0; i < 200000; ++i) {
            const uint32_t r = (uint32_t) (rng() % 4 == 0 ? rng() % 2000000 : rng() % 1000);   // a hot set and a long tail
            if (const uint8_t* p = c.lookup(r)) {
                expected_row(r, rb, want.data());
                if (std::memcmp(p, want.data(), rb) != 0) { CHECK(false, "rb %u: row %u came back wrong", rb, r); break; }
                ++hits;
            } else {
                expected_row(r, rb, row.data());
                c.insert(r, row.data());
            }
        }
        CHECK(c.size() <= c.capacity(), "rb %u: %llu rows in %llu slots", rb, (unsigned long long) c.size(),
              (unsigned long long) c.capacity());
        CHECK(hits > 100000, "rb %u: only %llu hits on a hot set that fits", rb, (unsigned long long) hits);
    }
    if (g_fail == 0) std::printf("ple ram: CLOCK row cache: OK\n");
}

/// The reader behind a --ple-ram tier: a cache sized in bytes, and the whole table filled in the background while
/// tickets are issued and collected on another thread - every row is the file's, before, during and after the fill.
void reader_ram_tiers(const std::string& path, uint32_t N, uint32_t rb) {
    std::mt19937 rng(rb * 3);
    for (bool thr : {false, true}) {
        {   // the cache, sized in bytes
            ng::PleReader rd;
            std::string err, note;
            CHECK(rd.open(path, HEADER, N, 16, 0, err, thr, rb), "open: %s", err.c_str());
            CHECK(rd.set_cache_bytes(8ull << 20, thr, note), "set_cache_bytes: %s", note.c_str());
            CHECK(rd.cache_bytes() > 0 && rd.cache_bytes() <= (8ull << 20), "cache bytes %llu", (unsigned long long) rd.cache_bytes());
            std::vector<uint32_t> hot(512);
            for (auto& r : hot) r = rng() % N;
            for (int pass = 0; pass < 3; ++pass) check_rows(rd, hot, N, rb, "ram cache");
            CHECK(rd.snapshot().cache_hits >= 512, "ram cache: %llu hits", (unsigned long long) rd.snapshot().cache_hits);
        }
        {   // the whole table, filled slowly (64 KiB pieces, 1 ms each) while another thread reads
            ng::PleReader rd;
            std::string err;
            CHECK(rd.open(path, HEADER, N, 32, 4096, err, thr, rb), "open: %s", err.c_str());
            CHECK(rd.start_ram_table(err, 1000, 64u << 10, thr), "start_ram_table: %s", err.c_str());
            const ng::PleRamTable* t = rd.ram_table();
            CHECK(t != nullptr && !t->ready(), "the RAM table is ready before its fill");
            if (g_fail) return;
            int during = 0;
            std::atomic<bool> stop{false};
            std::atomic<int> reader_fail{0};
            // a second thread hammering the RAM table directly (rows that landed must be the file's bytes)
            std::thread other([&] {
                std::mt19937 r2(99);
                std::vector<uint8_t> want(rb);
                while (!stop.load()) {
                    const uint32_t r = r2() % N;
                    if (const uint8_t* p = t->row(r)) {
                        expected_row(r, rb, want.data());
                        if (std::memcmp(p, want.data(), rb) != 0) ++reader_fail;
                    }
                }
            });
            while (!t->finished()) {
                std::vector<uint32_t> rows(64);
                for (auto& r : rows) r = rng() % N;
                check_rows(rd, rows, N, rb, "during the fill");
                ++during;
            }
            stop = true;
            other.join();
            CHECK(reader_fail.load() == 0, "%d rows read from the RAM table during its fill were wrong", reader_fail.load());
            CHECK(t->ready() && !t->failed(), "the fill failed: %s", t->note().c_str());
            const ng::ReaderStats mid = rd.snapshot();
            CHECK(during > 5 && mid.ram_hits > 0 && mid.reads > 0, "no race: %d tickets during the fill, %llu RAM hits, %llu reads",
                  during, (unsigned long long) mid.ram_hits, (unsigned long long) mid.reads);
            std::vector<uint32_t> after(4000);
            for (auto& r : after) r = rng() % N;
            check_rows(rd, after, N, rb, "after the fill");
            check_rows(rd, {0, N - 1, N, 0xFFFFFFFFu, 5, 5}, N, rb, "after the fill, edges");
            const ng::ReaderStats end = rd.snapshot();
            CHECK(end.reads == mid.reads, "rows were read from the SSD after the whole table was in RAM");
            CHECK(end.ram_hits >= mid.ram_hits + 4004, "RAM hits %llu -> %llu", (unsigned long long) mid.ram_hits,
                  (unsigned long long) end.ram_hits);
        }
        {   // closed in the middle of a fill: it stops, nothing leaks or crashes
            ng::PleReader rd;
            std::string err;
            CHECK(rd.open(path, HEADER, N, 16, 0, err, thr, rb), "open: %s", err.c_str());
            CHECK(rd.start_ram_table(err, 2000, 64u << 10, false), "start_ram_table: %s", err.c_str());
            check_rows(rd, {1, 2, 3}, N, rb, "before close");
            rd.close();
        }
    }
    if (g_fail == 0) std::printf("ple ram: reader tiers (row_bytes=%u): OK\n", rb);
}

// row_bytes: ng::ROW_BYTES (90, IQ4_NL) is the production default; 110 (#296, OrcaRouter's Q5_0 PLE rows) is
// run too, through the exact same generic row_bytes path -- nothing here is IQ4_NL-specific, so a second row
// size run here is the correctness evidence for lifting ngram.cpp's "Q5_0 PLE requires --ple-io mmap" refusal.
int selftest(const std::string& dir, uint32_t rb) {
    const uint32_t N = 500000;                          // 45 MB: large enough for thousands of distinct pages
    const std::string path = dir + "/ple_reader_selftest_" + std::to_string(rb) + ".bin";
    if (!make_table(path, N, rb)) { std::fprintf(stderr, "cannot write %s\n", path.c_str()); return 2; }
    std::mt19937 rng(7);
    for (bool thr : {false, true})
    for (uint64_t cache : {0ull, 4096ull}) {
        for (uint32_t inflight : {1u, 8u, 64u}) {
            ng::PleReader rd;
            std::string err;
            CHECK(rd.open(path, HEADER, N, inflight, cache, err, thr, rb), "open: %s", err.c_str());
            // decode-shaped tickets: 16 random rows
            for (int t = 0; t < 200; ++t) {
                std::vector<uint32_t> rows(16);
                for (auto& r : rows) r = rng() % N;
                check_rows(rd, rows, N, rb, "decode");
            }
            // rows that straddle a 4 KiB boundary: byte offset of row r is HEADER + rb * r
            std::vector<uint32_t> straddle;
            for (uint32_t r = 0; r < N && straddle.size() < 64; ++r) {
                const uint64_t a = HEADER + (uint64_t) r * rb;
                if (a / 4096 != (a + rb - 1) / 4096) straddle.push_back(r);
            }
            check_rows(rd, straddle, N, rb, "straddle");
            // duplicates, neighbours on one page, the first and last rows, and out-of-range rows
            check_rows(rd, {5, 5, 6, 7, 5, 0, N - 1, N, 0xFFFFFFFFu, 44, 45}, N, rb, "dedup/edges");
            // a prefill-shaped ticket much larger than the in-flight window
            std::vector<uint32_t> bulk(20000);
            for (auto& r : bulk) r = rng() % N;
            check_rows(rd, bulk, N, rb, "bulk");
            // two tickets in flight at once, collected in reverse order
            std::vector<uint32_t> a(16), b(16);
            for (auto& r : a) r = rng() % N;
            for (auto& r : b) r = rng() % N;
            std::vector<uint8_t> oa(16 * rb), ob(16 * rb);
            const auto ta = rd.issue(a.data(), 16, oa.data());
            const auto tb = rd.issue(b.data(), 16, ob.data());
            CHECK(rd.collect(tb, err) && rd.collect(ta, err), "two tickets: %s", err.c_str());
            std::vector<uint8_t> want(rb);
            for (int i = 0; i < 16; ++i) {
                expected_row(a[i], rb, want.data());
                CHECK(!std::memcmp(want.data(), &oa[i * rb], rb), "ticket a row %d", i);
                expected_row(b[i], rb, want.data());
                CHECK(!std::memcmp(want.data(), &ob[i * rb], rb), "ticket b row %d", i);
            }
            if (cache > 0) CHECK(rd.stats().cache_hits > 0, "the row cache never hit");
            CHECK(rd.cache_size() <= rd.cache_capacity(), "row cache exceeded its bound");
        }
    }
    // fault injection: a 3 ms delay must be observed, and must not change the bytes
    for (bool thr : {false, true}) {
        ng::PleReader rd;
        std::string err;
        CHECK(rd.open(path, HEADER, N, 16, 0, err, thr, rb), "open: %s", err.c_str());
        rd.set_injected_delay_us(3000);
        std::vector<uint32_t> rows(16);
        for (auto& r : rows) r = rng() % N;
        const double t0 = now_us();
        check_rows(rd, rows, N, rb, "delayed");
        CHECK(now_us() - t0 >= 3000, "injected delay not observed (%.0f us)", now_us() - t0);
        CHECK(rd.stats().late_injected > 0, "no read was held back");
    }
    // keep-alive: while rows are asked for, a page goes out after `period` without a read; it stops once the
    // window after the last issue has passed, starts again with the next issue (even one the row cache serves),
    // and never shows up as a row read or changes a row
    {
        ng::PleReader rd;
        std::string err;
        CHECK(rd.open(path, HEADER, N, 16, 4096, err, true, rb), "open: %s", err.c_str());
        rd.set_keepalive(20.0, 0.5);
        std::vector<uint32_t> rows(16);
        for (auto& r : rows) r = rng() % N;
        check_rows(rd, rows, N, rb, "keep-alive, first ticket");
        const uint64_t reads0 = rd.snapshot().reads;
        const auto nap = [](int ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); };
        nap(300);
        const uint64_t k1 = rd.snapshot().keepalive_reads;
        CHECK(k1 >= 8 && k1 <= 20, "keep-alive: %llu reads in 300 ms at a 20 ms period", (unsigned long long) k1);
        CHECK(rd.snapshot().reads == reads0, "keep-alive reads were counted as row reads");
        nap(600);                                          // the 0.5 s window has passed
        const uint64_t k2 = rd.snapshot().keepalive_reads;
        nap(300);
        const uint64_t k3 = rd.snapshot().keepalive_reads;
        CHECK(k3 == k2, "keep-alive went on after the window (%llu -> %llu)", (unsigned long long) k2,
              (unsigned long long) k3);
        CHECK(k2 <= k1 + 20, "keep-alive: %llu reads by the end of a 0.5 s window", (unsigned long long) k2);
        check_rows(rd, rows, N, rb, "keep-alive, cached ticket");   // the row cache serves all 16: no row read
        CHECK(rd.snapshot().reads == reads0, "cached rows were read again");
        nap(200);
        CHECK(rd.snapshot().keepalive_reads >= k3 + 5, "the keep-alive did not start again (%llu -> %llu)",
              (unsigned long long) k3, (unsigned long long) rd.snapshot().keepalive_reads);
        std::vector<uint32_t> more(2000);
        for (auto& r : more) r = rng() % N;
        check_rows(rd, more, N, rb, "keep-alive, rows afterwards");
        rd.set_keepalive(0, 0.5);                           // off
        const uint64_t k4 = rd.snapshot().keepalive_reads;
        nap(200);
        CHECK(rd.snapshot().keepalive_reads <= k4 + 1, "keep-alive went on after it was turned off");
        rd.reset_stats();
        CHECK(rd.snapshot().keepalive_reads == 0 && rd.snapshot().keepalive_us_max == 0, "reset_stats kept keep-alive counts");
    }
    {   // the caller's thread does the reads: no worker, so no keep-alive
        ng::PleReader rd;
        std::string err;
        CHECK(rd.open(path, HEADER, N, 16, 0, err, false, rb), "open: %s", err.c_str());
        rd.set_keepalive(20.0, 1.0);
        std::vector<uint32_t> rows(16);
        for (auto& r : rows) r = rng() % N;
        check_rows(rd, rows, N, rb, "keep-alive, caller thread");
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        CHECK(rd.snapshot().keepalive_reads == 0, "keep-alive without the worker thread");
    }
    reader_ram_tiers(path, N, rb);
    std::filesystem::remove(path);
    std::printf("ple_reader selftest (row_bytes=%u): %s\n", rb, g_fail ? "FAILED" : "OK");
    return g_fail ? 1 : 0;
}

int real(const std::string& gguf, int n_random, const std::string& tokens_path, uint32_t inflight, bool direct_first,
         bool direct_only, bool sync_submit) {
    k::PleTable mm, direct;
    std::string err;
    k::PleIoOptions mo;
    mo.mode = k::PleIo::Mmap;
    k::PleIoOptions dopt;
    dopt.cache_rows = 0;                               // measure the SSD, not the cache
    dopt.max_inflight = inflight;
    dopt.io_thread = !sync_submit;
    // `--direct-only` measures the direct path with NO mapping of the file alive anywhere in the process: a
    // live section on the same file forces the file system to keep cached and non-cached views coherent.
    if (!direct_only && !mm.open(gguf, err, mo)) { std::fprintf(stderr, "mmap open: %s\n", err.c_str()); return 2; }
    if (!direct.open(gguf, err, dopt)) { std::fprintf(stderr, "direct open: %s\n", err.c_str()); return 2; }
    std::vector<std::vector<uint32_t>> tickets;
    std::mt19937_64 rng(11);
    for (int t = 0; t < n_random / 16; ++t) {
        std::vector<uint32_t> r(16);
        for (auto& x : r) x = (uint32_t) (rng() % direct.rows());
        tickets.push_back(r);
    }
    if (!tokens_path.empty()) {
        std::ifstream f(tokens_path);
        std::string text((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
        for (char& c : text) if (c == ',') c = ' ';
        std::istringstream in(text);
        std::vector<int32_t> ids;
        for (int32_t v; in >> v;) ids.push_back(v);
        const k::PleConsts C = k::ple_artifact_consts();
        for (size_t i = 0; i < ids.size(); ++i) {
            const int32_t prev[2] = {i >= 2 ? ids[i - 2] : k::TOKEN_NULL, i >= 1 ? ids[i - 1] : k::TOKEN_NULL};
            std::vector<uint32_t> r(16);
            k::ngram_rows(&ids[i], prev, 1, C, r.data());
            tickets.push_back(r);
        }
    }
    std::vector<float> a(k::NG_N_EMBD), b(k::NG_N_EMBD);
    double t_mm = 0, t_dir = 0, t_issue = 0;
    for (const auto& r : tickets) {
        for (int pass = 0; pass < 2; ++pass) {
            const bool do_direct = (pass == 0) == direct_first;
            const double t0 = now_us();
            if (!do_direct) {
                if (direct_only) continue;
                mm.gather(r.data(), a.data());
                t_mm += now_us() - t0;
            } else {
                const double ti = now_us();
                const bool issued = direct.issue(r.data());
                t_issue += now_us() - ti;
                if (!issued || !direct.collect(b.data(), err)) {
                    std::fprintf(stderr, "direct: %s\n", err.c_str());
                    return 1;
                }
                t_dir += now_us() - t0;
            }
        }
        if (!direct_only)
            CHECK(!std::memcmp(a.data(), b.data(), a.size() * sizeof(float)), "token rows differ between mmap and direct");
    }
    std::printf("tokens %zu: mmap %.1f us/token, direct %.1f us/token (issue on this thread %.1f us)\n%s\n",
                tickets.size(), t_mm / (double) tickets.size(), t_dir / (double) tickets.size(),
                t_issue / (double) tickets.size(), direct.io_report().c_str());
    std::printf("ple_reader real-table check: %s\n", g_fail ? "FAILED" : "OK (bit-identical)");
    return g_fail ? 1 : 0;
}

}  // namespace

int main(int argc, char** argv) {
    std::string gguf, dir = std::filesystem::temp_directory_path().string(), tokens;
    int rows = 20000;
    uint32_t inflight = 64;
    bool direct_first = false;
    bool direct_only = false;
    bool sync_submit = false;
    bool self = false;
    std::string make_path, make_fmt, ram_path;   // --make-table PATH FORMAT (uses --rows), --ram-time PATH
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        if (a == "--selftest") self = true;
        else if (a == "--make-table" && i + 2 < argc) { make_path = argv[i + 1]; make_fmt = argv[i + 2]; i += 2; }
        else if (a == "--ram-time" && i + 1 < argc) ram_path = argv[++i];
        else if (a == "--dir" && i + 1 < argc) dir = argv[++i];
        else if (a == "--gguf" && i + 1 < argc) gguf = argv[++i];
        else if (a == "--rows" && i + 1 < argc) rows = std::atoi(argv[++i]);
        else if (a == "--tokens" && i + 1 < argc) tokens = argv[++i];
        else if (a == "--inflight" && i + 1 < argc) inflight = (uint32_t) std::atoi(argv[++i]);
        else if (a == "--direct-first") direct_first = true;
        else if (a == "--direct-only") direct_only = true;
        else if (a == "--sync") sync_submit = true;
        else { std::fprintf(stderr, "usage: ple_reader_test --selftest [--dir D] | --gguf SHARD2 [--rows N] [--tokens F]\n"); return 2; }
    }
    if (self) {
        std::setvbuf(stdout, nullptr, _IONBF, 0);  // a failure's lines and the passes before it, in order
        // ng::ROW_BYTES (90, IQ4_NL, production default) and 110 (#296, OrcaRouter's Q5_0 PLE rows) through the
        // same generic row_bytes path -- see the comment on selftest().
        ple_ram_budget();                          // --ple-ram: the option, the budget, the downgrades
        clock_cache();                             // the CLOCK row cache
        all_formats_round_trip(dir);               // every format of k::ple_formats(), both readers, vs its dequantizer
        if (g_fail != 0) return 1;
        const int r90 = selftest(dir, ng::ROW_BYTES);
        const int r110 = selftest(dir, 110);
        return r90 != 0 ? r90 : r110;
    }
    if (!make_path.empty()) {                      // a big synthetic table, for timing --ple-io ram's fault-in
        for (int i = 0; i < k::ple_format_count(); ++i) {
            const k::PleFormatInfo& f = k::ple_formats()[i];
            if (make_fmt != f.name) continue;
            const std::string tmp = write_format_table(std::filesystem::path(make_path).parent_path().string(), f, (uint32_t) rows);
            if (tmp.empty()) return 1;
            std::filesystem::rename(tmp, make_path);
            std::printf("wrote %s: %s, %d rows, %.2f GiB\n", make_path.c_str(), f.name, rows,
                        (double) rows * f.row_bytes / (1024.0 * 1024.0 * 1024.0));
            return 0;
        }
        std::fprintf(stderr, "unknown format %s\n", make_fmt.c_str());
        return 2;
    }
    if (!ram_path.empty()) {                       // open mapped and locked (--ple-io ram): the seconds it takes
        k::PleTable t;
        k::PleIoOptions io;
        io.mode = k::PleIo::Mmap;
        io.lock = true;
        std::string err;
        const double t0 = now_us();
        const bool ok = t.open(ram_path, err, io);
        std::printf("ram open: %s, format %s, locked %d, %.2f s\n", ok ? "ok" : err.c_str(), ok ? t.format() : "-", ok && t.locked(),
                    (now_us() - t0) / 1e6);
        return ok ? 0 : 1;
    }
    if (!gguf.empty()) return real(gguf, rows, tokens, inflight, direct_first, direct_only, sync_submit);
    std::fprintf(stderr, "nothing to do\n");
    return 2;
}
