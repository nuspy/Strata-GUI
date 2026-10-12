// src/ngram/ple_ram.cpp - see include/strata/ngram/ple_ram.hpp.
#include "strata/ngram/ple_ram.hpp"
#include "strata/platform/direct_file.hpp"
#include "strata/platform/memory.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <new>

#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#else
#include <sys/mman.h>
#endif

namespace strata::ngram {

using platform::Completion;
using platform::DirectFile;
using platform::now_us;

namespace {
constexpr uint64_t KPAGE = 4096;
constexpr uint64_t GIB = 1ull << 30;
constexpr uint64_t MIN_CACHE = 64ull << 20;
constexpr uint64_t MAX_SIZE = 4096ull << 30;

uint64_t round_up(uint64_t v, uint64_t a) { return (v + a - 1) / a * a; }

std::string lower_trim(const std::string& s) {
    size_t a = 0, b = s.size();
    while (a < b && std::isspace((unsigned char) s[a])) ++a;
    while (b > a && std::isspace((unsigned char) s[b - 1])) --b;
    std::string out;
    for (size_t i = a; i < b; ++i) out += (char) std::tolower((unsigned char) s[i]);
    return out;
}
}  // namespace

// ------------------------------------------------------------------------------------------------ the option
bool parse_ple_ram(const std::string& text, PleRamRequest& out, std::string& err) {
    const std::string t = lower_trim(text);
    out = PleRamRequest{};
    if (t == "off" || t == "none" || t == "0") { out.mode = PleRamRequest::Mode::Off; return true; }
    if (t == "auto") { out.mode = PleRamRequest::Mode::Auto; return true; }
    if (t == "full" || t == "all") { out.mode = PleRamRequest::Mode::Full; return true; }
    const char* s = t.c_str();
    char* end = nullptr;
    const double v = std::strtod(s, &end);
    if (end == s || !(v > 0) || !std::isfinite(v)) {
        err = "--ple-ram takes off, auto, full or a size such as 4GiB (got \"" + text + "\")";
        return false;
    }
    std::string unit = lower_trim(end);
    double scale = (double) GIB;
    if (unit.empty() || unit == "g" || unit == "gb" || unit == "gib") scale = (double) GIB;
    else if (unit == "m" || unit == "mb" || unit == "mib") scale = (double) (1ull << 20);
    else {
        err = "--ple-ram: unknown unit \"" + unit + "\" (GiB or MiB)";
        return false;
    }
    const double bytes = v * scale;
    if (bytes < (double) MIN_CACHE || bytes > (double) MAX_SIZE) {
        err = "--ple-ram: a size from 64 MiB to 4096 GiB (got \"" + text + "\")";
        return false;
    }
    out.mode = PleRamRequest::Mode::Bytes;
    out.bytes = (uint64_t) bytes;
    return true;
}

std::string gib_text(uint64_t bytes) {
    char buf[32];
    const double g = (double) bytes / (double) GIB;
    if (bytes > 0 && g < 0.1) {                                  // a test table, or a small cache
        std::snprintf(buf, sizeof buf, "%.1f MiB", (double) bytes / (double) (1ull << 20));
        return buf;
    }
    const int decimals = std::fabs(g - std::round(g)) < 0.005 ? 0 : g >= 10 || std::fabs(g * 10 - std::round(g * 10)) < 0.05 ? 1 : 2;
    std::snprintf(buf, sizeof buf, "%.*f GiB", decimals, g);   // "16 GiB", "26.8 GiB", "0.5 GiB", "0.25 GiB"
    return buf;
}

std::string ple_ram_text(const PleRamRequest& r) {
    switch (r.mode) {
        case PleRamRequest::Mode::Off: return "off";
        case PleRamRequest::Mode::Auto: return "auto";
        case PleRamRequest::Mode::Full: return "full";
        case PleRamRequest::Mode::Bytes: return gib_text(r.bytes);
    }
    return "?";
}

double clock_cache_bytes_per_row(uint32_t row_bytes) {
    return (double) row_bytes + 4.0 + 4.0 / (double) ClockRowCache::WAYS;
}

uint64_t ple_ram_full_bytes(uint64_t table_offset, uint64_t table_bytes) {
    return round_up(table_offset % KPAGE + table_bytes, KPAGE);
}

uint64_t ple_ram_room(const PleRamBudget& b) {
    const uint64_t reserve = (uint64_t) ((double) b.total_phys * b.reserve_frac);
    const uint64_t take = reserve + b.planned;
    uint64_t room = b.avail_phys > take ? b.avail_phys - take : 0;
    // Lo stesso margine anche sulla memoria impegnata (RAM + file di paging): su Windows la VRAM si conta lì, e un
    // tier che la riempie fino al limite lascia gli altri processi (e il motore) senza memoria — il 12/10/2026 «auto»
    // aveva scelto 16 GiB lasciando 4.7 GiB su 143.6. Il file di paging non deve mai crescere per far posto al tier.
    // Sulla memoria impegnata il margine è il 15% del suo limite (se noto), come nella regola del proprietario e nel
    // controllo del Loader e degli script di avvio; mai meno di quello della RAM fisica.
    if (b.commit_avail != ~0ull) {
        const uint64_t commit_take = std::max(reserve, (uint64_t) ((double) b.commit_limit * b.reserve_frac)) + b.planned;
        room = std::min(room, b.commit_avail > commit_take ? b.commit_avail - commit_take : 0);
    }
    return room;
}

PleRamDecision choose_ple_ram(const PleRamRequest& req, uint64_t full_bytes, uint32_t row_bytes, const PleRamBudget& b) {
    (void) row_bytes;
    PleRamDecision d;
    const uint64_t room = ple_ram_room(b);
    char budget[320];
    std::snprintf(budget, sizeof budget, "room %s: %s available, %s (%.0f%% of %s) kept free, %s still to allocate%s",
                  gib_text(room).c_str(), gib_text(b.avail_phys).c_str(),
                  gib_text((uint64_t) ((double) b.total_phys * b.reserve_frac)).c_str(), b.reserve_frac * 100.0,
                  gib_text(b.total_phys).c_str(), gib_text(b.planned).c_str(),
                  b.commit_avail == ~0ull ? "" : (", commit headroom " + gib_text(b.commit_avail)).c_str());
    // the rungs, largest first: the whole table, then the cache sizes below it
    struct Rung { PleRamDecision::Kind kind; uint64_t bytes; };
    std::vector<Rung> rungs{{PleRamDecision::Kind::Full, full_bytes}};
    for (uint64_t c : kPleRamLadder)
        if (c < full_bytes) rungs.push_back({PleRamDecision::Kind::Cache, c});
    const auto name = [](const Rung& r) {
        return r.kind == PleRamDecision::Kind::Full ? "the whole table (" + gib_text(r.bytes) + ")"
                                                    : "a " + gib_text(r.bytes) + " row cache";
    };
    const auto take = [&](const Rung& r) { d.kind = r.kind; d.bytes = r.bytes; };
    switch (req.mode) {
        case PleRamRequest::Mode::Off:
            d.why = "off (--ple-ram off): rows are read from the SSD through the --ple-row-cache cache";
            return d;
        case PleRamRequest::Mode::Auto:
            for (const Rung& r : rungs)
                if (r.bytes <= room) {
                    take(r);
                    d.why = "auto: " + name(r) + " in RAM (" + budget + ")";
                    return d;
                }
            d.why = std::string("auto: off, too little RAM to spare (") + budget + ")";
            return d;
        case PleRamRequest::Mode::Full:
        case PleRamRequest::Mode::Bytes: {
            Rung want = rungs[0];
            std::string asked = "full";
            if (req.mode == PleRamRequest::Mode::Bytes) {
                asked = gib_text(req.bytes);
                if (req.bytes < full_bytes) want = {PleRamDecision::Kind::Cache, req.bytes};
                else asked += ", the whole table";
            }
            if (want.bytes <= room) {
                take(want);
                d.why = "--ple-ram " + asked + ": " + name(want) + " in RAM (" + budget + ")";
                return d;
            }
            d.downgraded = true;
            for (const Rung& r : rungs)
                if (r.bytes < want.bytes && r.bytes <= room) {
                    take(r);
                    d.why = "--ple-ram " + asked + " does not fit, lowered to " + name(r) + " (" + budget + ")";
                    return d;
                }
            d.why = "--ple-ram " + asked + " does not fit and no smaller size does: off (" + budget + ")";
            return d;
        }
    }
    return d;
}

// ------------------------------------------------------------------------------------------------ memory
void* ram_alloc(uint64_t bytes) {
    if (bytes == 0) return nullptr;
#if defined(_WIN32)
    return VirtualAlloc(nullptr, (SIZE_T) bytes, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
#else
    void* p = mmap(nullptr, (size_t) bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    return p == MAP_FAILED ? nullptr : p;
#endif
}

void ram_free(void* p, uint64_t bytes) {
    if (p == nullptr) return;
#if defined(_WIN32)
    (void) bytes;
    VirtualFree(p, 0, MEM_RELEASE);
#else
    munmap(p, (size_t) bytes);
#endif
}

// ------------------------------------------------------------------------------------------------ the CLOCK cache
ClockRowCache::~ClockRowCache() { reset(); }

void ClockRowCache::reset() {
    if (locked_) platform::unlock_resident(mem_, mem_bytes_);
    ram_free(mem_, mem_bytes_);
    mem_ = nullptr;
    mem_bytes_ = 0;
    keys_ = clock_ = nullptr;
    data_ = nullptr;
    sets_ = 0;
    used_ = 0;
    locked_ = false;
}

bool ClockRowCache::init_rows(uint64_t rows, uint32_t row_bytes, bool lock, std::string& note) {
    reset();
    rb_ = row_bytes;
    const uint64_t sets = rows / WAYS;
    if (sets == 0 || row_bytes == 0) return true;
    const uint64_t per_set = (uint64_t) WAYS * 4 + 4 + (uint64_t) WAYS * row_bytes;
    const uint64_t bytes = sets * per_set;
    mem_ = ram_alloc(bytes);
    if (mem_ == nullptr) {
        note = "cannot allocate " + gib_text(bytes) + " for the PLE row cache";
        return false;
    }
    mem_bytes_ = bytes;
    sets_ = sets;
    keys_ = (uint32_t*) mem_;
    clock_ = keys_ + sets * WAYS;
    data_ = (uint8_t*) (clock_ + sets);
    if (lock) {
        const platform::LockResult lr = platform::lock_resident(mem_, mem_bytes_);
        locked_ = lr.ok && lr.locked_bytes >= mem_bytes_;
        if (!locked_ && lr.locked_bytes > 0) platform::unlock_resident(mem_, lr.locked_bytes);
        note = locked_ ? "locked in RAM" : "not locked (" + lr.note + "): it may be paged out under memory pressure";
    }
    return true;
}

bool ClockRowCache::init_bytes(uint64_t bytes, uint32_t row_bytes, bool lock, std::string& note) {
    const uint64_t per_set = (uint64_t) WAYS * 4 + 4 + (uint64_t) WAYS * row_bytes;
    return init_rows(row_bytes == 0 ? 0 : bytes / per_set * WAYS, row_bytes, lock, note);
}

uint64_t ClockRowCache::set_of(uint32_t row) const {
    uint64_t x = row * 0x9E3779B97F4A7C15ull;
    return (x ^ (x >> 29)) % sets_;
}

const uint8_t* ClockRowCache::lookup(uint32_t row) {
    if (sets_ == 0) return nullptr;
    const uint64_t s = set_of(row);
    const uint32_t key = row + 1;
    for (uint32_t w = 0; w < WAYS; ++w)
        if (keys_[s * WAYS + w] == key) {
            uint32_t& c = clock_[s];
            if (((c >> (2 * w)) & 3u) < 3u) c += 1u << (2 * w);   // a use: the counter climbs to 3 at most
            return data_ + (s * WAYS + w) * rb_;
        }
    return nullptr;
}

bool ClockRowCache::contains(uint32_t row) const {
    if (sets_ == 0) return false;
    const uint64_t s = set_of(row);
    for (uint32_t w = 0; w < WAYS; ++w)
        if (keys_[s * WAYS + w] == row + 1) return true;
    return false;
}

void ClockRowCache::insert(uint32_t row, const uint8_t* bytes) {
    if (sets_ == 0 || row == 0xFFFFFFFFu || contains(row)) return;
    const uint64_t s = set_of(row);
    uint32_t c = clock_[s];
    uint32_t victim = WAYS;
    for (uint32_t w = 0; w < WAYS; ++w)
        if (keys_[s * WAYS + w] == 0) { victim = w; ++used_; break; }
    if (victim == WAYS) {
        // CLOCK: the hand takes the first way whose counter is 0, lowering every used one it passes; at most four
        // turns of the set (a counter is 3 at most)
        uint32_t hand = (c >> 16) & 7u;
        for (;;) {
            const uint32_t k = (c >> (2 * hand)) & 3u;
            if (k == 0) { victim = hand; hand = (hand + 1) & 7u; break; }
            c -= 1u << (2 * hand);
            hand = (hand + 1) & 7u;
        }
        c = (c & 0xFFFFu) | (hand << 16);
    }
    c = (c & ~(3u << (2 * victim))) | (1u << (2 * victim));   // a new row starts at 1: it survives one pass
    clock_[s] = c;
    keys_[s * WAYS + victim] = row + 1;
    std::memcpy(data_ + (s * WAYS + victim) * rb_, bytes, rb_);
}

// ------------------------------------------------------------------------------------------------ the full table
PleRamTable::~PleRamTable() { stop(); }

bool PleRamTable::start(const std::string& path, uint64_t table_offset, uint64_t n_rows, uint32_t row_bytes,
                        std::string& err, uint32_t piece, uint32_t inflight, double piece_delay_us, bool lock,
                        bool log) {
    stop();
    if (row_bytes == 0 || n_rows == 0 || n_rows > 0xFFFFFFFFull) { err = "PleRamTable: no table"; return false; }
    if (piece == 0 || piece % KPAGE != 0 || inflight == 0) { err = "PleRamTable: bad piece size"; return false; }
    pad_ = table_offset % KPAGE;
    file_base_ = table_offset - pad_;
    n_rows_ = n_rows;
    rb_ = row_bytes;
    piece_ = piece;
    inflight_ = inflight;
    buf_bytes_ = ple_ram_full_bytes(table_offset, n_rows * (uint64_t) row_bytes);
    n_pieces_ = (buf_bytes_ + piece_ - 1) / piece_;
    buf_ = (uint8_t*) ram_alloc(buf_bytes_);
    if (buf_ == nullptr) {
        err = "cannot allocate " + gib_text(buf_bytes_) + " for the PLE table in RAM";
        buf_bytes_ = 0;
        return false;
    }
    pieces_ = new (std::nothrow) std::atomic<uint8_t>[n_pieces_];
    if (pieces_ == nullptr) { err = "PleRamTable: out of memory"; stop(); return false; }
    for (uint64_t i = 0; i < n_pieces_; ++i) pieces_[i].store(0, std::memory_order_relaxed);
    filled_.store(0);
    done_.store(false);
    stop_.store(false);
    failed_ = locked_ = false;
    fill_s_ = 0;
    note_.clear();
    // the file is opened here, so a path that cannot be read is said now and not from the fill thread
    {
        DirectFile probe;
        if (!probe.open(path, err)) { stop(); return false; }
        if (probe.size() < table_offset + n_rows * (uint64_t) row_bytes) {
            err = "PleRamTable: the table extends past the end of " + path;
            stop();
            return false;
        }
    }
    try {
        thread_ = std::thread([this, path, piece_delay_us, lock, log] { fill(path, piece_delay_us, lock, log); });
    } catch (...) {
        err = "PleRamTable: cannot start the fill thread";
        stop();
        return false;
    }
    return true;
}

void PleRamTable::fill(std::string path, double piece_delay_us, bool lock, bool log) {
    const double t0 = now_us();
    DirectFile file;
    std::string err;
    bool bad = !file.open(path, err);
    const uint64_t want_end = pad_ + n_rows_ * (uint64_t) rb_;   // bytes of the buffer that must be read
    uint64_t next = 0, in_flight = 0;
    Completion got[64];
    while (!bad || in_flight > 0) {
        while (!bad && !stop_.load(std::memory_order_relaxed) && in_flight < inflight_ && next < n_pieces_) {
            const uint64_t off = next * piece_;
            const uint32_t len = (uint32_t) std::min<uint64_t>(piece_, buf_bytes_ - off);
            if (!file.submit(file_base_ + off, buf_ + off, len, next, err)) { bad = true; break; }
            ++next;
            ++in_flight;
        }
        if (in_flight == 0) break;   // everything submitted has landed (or nothing more can go out)
        const int n = file.wait(got, 64, 200);
        for (int i = 0; i < n; ++i) {
            if (got[i].tag == DirectFile::WAKE_TAG) continue;
            --in_flight;
            const uint64_t p = got[i].tag, off = p * piece_;
            const uint64_t need = std::min<uint64_t>(std::min<uint64_t>(piece_, buf_bytes_ - off), want_end > off ? want_end - off : 0);
            if (!got[i].ok || got[i].bytes < need) {
                if (!bad) err = "a read of the table failed at " + std::to_string((unsigned long long) (file_base_ + off));
                bad = true;
                continue;
            }
            if (piece_delay_us > 0) std::this_thread::sleep_for(std::chrono::microseconds((int64_t) piece_delay_us));
            pieces_[p].store(1, std::memory_order_release);
            filled_.fetch_add(std::min<uint64_t>(piece_, buf_bytes_ - off), std::memory_order_relaxed);
        }
        if (stop_.load(std::memory_order_relaxed) && !bad) { bad = true; err = "stopped"; }
    }
    file.close();
    fill_s_ = (now_us() - t0) / 1e6;
    if (!bad && next == n_pieces_) {
        if (lock) {
            const platform::LockResult lr = platform::lock_resident(buf_, buf_bytes_);
            locked_ = lr.ok && lr.locked_bytes >= buf_bytes_;
            if (!locked_ && lr.locked_bytes > 0) platform::unlock_resident(buf_, lr.locked_bytes);
            note_ = locked_ ? "locked in RAM" : "not locked (" + lr.note + "): it may be paged out under memory pressure";
        } else {
            note_ = "not locked (as asked)";
        }
    } else {
        failed_ = true;
        note_ = err.empty() ? "the fill stopped" : err;
    }
    if (log && !stop_.load(std::memory_order_relaxed)) {
        if (failed_)
            std::fprintf(stderr, "strata: the PLE table's copy in RAM stopped (%s): the rest of its rows are read from the "
                                 "SSD\n", note_.c_str());
        else
            std::fprintf(stderr, "strata: the PLE table is in RAM: %s in %.1f s (%.2f GiB/s), %s\n", gib_text(buf_bytes_).c_str(),
                         fill_s_, fill_s_ > 0 ? (double) buf_bytes_ / (double) GIB / fill_s_ : 0.0, note_.c_str());
    }
    done_.store(true, std::memory_order_release);
}

bool PleRamTable::wait(double timeout_s) const {
    const double end = now_us() + timeout_s * 1e6;
    while (!finished()) {
        if (now_us() >= end) return false;
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
    return ready();
}

void PleRamTable::stop() {
    stop_.store(true);
    if (thread_.joinable()) thread_.join();
    if (locked_) platform::unlock_resident(buf_, buf_bytes_);
    ram_free(buf_, buf_bytes_);
    buf_ = nullptr;
    buf_bytes_ = 0;
    delete[] pieces_;
    pieces_ = nullptr;
    n_pieces_ = 0;
    n_rows_ = 0;
    locked_ = false;
    done_.store(false);
}

}  // namespace strata::ngram
