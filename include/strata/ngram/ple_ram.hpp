// include/strata/ngram/ple_ram.hpp - --ple-ram: the n-gram table's RAM tier, in front of the direct SSD reads.
//
// The table (per_layer_token_embd.weight, 320,001,536 rows; 26.8 GiB as IQ4_NL) is read from the SSD a row at a time
// (ple_reader.hpp). `--ple-ram` puts RAM in front of those reads, as much as the PC can spare:
//
//   off       the bounded row cache of --ple-row-cache only (1,048,576 rows, ~95 MB), as before
//   <N>GiB    the row cache sized in bytes (~94 B a 90-byte row: the row, a 4-byte key, CLOCK bits), locked in RAM
//   full      the whole table in one anonymous buffer (not a file mapping), filled by large sequential unbuffered
//             reads (8 x 16 MiB in flight: seconds from an NVMe, not the minute of faulting a mapping in), then locked.
//             Not registered with CUDA: the WDDM shared-memory budget (about half of the RAM) belongs to the expert arena
//   auto      the largest of full, 16, 8, 4, 2, 0.5 GiB or off that fits the budget below
//
// THE BUDGET is physical RAM, never the page file: what is available now, minus 15% of the PC's RAM kept free,
// minus what the engine has still to allocate; and never more than the commit headroom (RAM + the page file as it is,
// so the allocation cannot fail, but the 15% physical floor is what decides). The engine decides after the expert
// arena and the VRAM tier are set up, so their RAM is already counted out, and fills the tier in the background:
// rows are read direct until their part of the table has landed. An explicit size that does not fit is LOWERED to
// the largest one that does, with a warning (recommend, never force a PC into its page file).
#pragma once

#include <atomic>
#include <cstdint>
#include <string>
#include <thread>
#include <vector>

namespace strata::ngram {

/// `--ple-ram` as given.
struct PleRamRequest {
    enum class Mode : uint8_t { Off, Auto, Full, Bytes };
    Mode mode = Mode::Off;
    uint64_t bytes = 0;   ///< Mode::Bytes: the row cache's size
};

/// "off", "auto", "full", or a size in GiB: "4GiB", "0.5GiB", "4G", "4 GiB" or a bare "4" (GiB). False (and `err`)
/// for anything else, a size below 64 MiB, or above 4096 GiB.
bool parse_ple_ram(const std::string& text, PleRamRequest& out, std::string& err);
std::string ple_ram_text(const PleRamRequest& r);   ///< "auto", "full", "4 GiB" ...
std::string gib_text(uint64_t bytes);               ///< "0.5 GiB", "16 GiB", "26.8 GiB"

/// Bytes the CLOCK row cache takes per row: the row, its 4-byte key, and its share of the set's 4-byte CLOCK word.
double clock_cache_bytes_per_row(uint32_t row_bytes);
/// The full tier's buffer: the table from the 4 KiB page that holds its first byte, rounded up to whole pages.
uint64_t ple_ram_full_bytes(uint64_t table_offset, uint64_t table_bytes);

/// The memory the budget reads (bytes).
struct PleRamBudget {
    uint64_t total_phys = 0;         ///< the PC's physical RAM
    uint64_t avail_phys = 0;         ///< physical RAM available now
    uint64_t commit_avail = ~0ull;   ///< commit headroom now (limit - charged); ~0 = no limit known
    uint64_t commit_limit = 0;       ///< the commit limit (RAM + page file); 0 = not known
    uint64_t planned = 0;            ///< what the engine has still to allocate (not in `avail_phys` yet)
    double reserve_frac = 0.15;      ///< share of `total_phys` (and of `commit_limit` on the commit) that stays free
};
/// RAM the tier may take: min(avail - reserve - planned, commit headroom - planned), 0 when there is none.
uint64_t ple_ram_room(const PleRamBudget& b);

struct PleRamDecision {
    enum class Kind : uint8_t { Off, Cache, Full };
    Kind kind = Kind::Off;
    uint64_t bytes = 0;        ///< RAM the tier takes: the full buffer, or the cache's size
    bool downgraded = false;   ///< an explicit size did not fit and was lowered
    std::string why;           ///< one line for the log: what was chosen and why
};
/// The auto ladder: full, then these cache sizes (only those below the table: a cache as big as the table is the table).
inline constexpr uint64_t kPleRamLadder[] = {16ull << 30, 8ull << 30, 4ull << 30, 2ull << 30, 512ull << 20};
/// What --ple-ram gets on this PC (`full_bytes` = ple_ram_full_bytes(...)). Auto: the largest rung that fits the room.
/// Full or <N>GiB: as asked when it fits, else the largest smaller rung that does (`downgraded`), else off. A size of
/// at least the table is the full tier. Off: off.
PleRamDecision choose_ple_ram(const PleRamRequest& req, uint64_t full_bytes, uint32_t row_bytes, const PleRamBudget& b);

// ---------------------------------------------------------------------------------------------------------------

/// Anonymous, zero-filled, page-aligned memory (VirtualAlloc MEM_COMMIT on Windows: charged to the commit limit at
/// once; mmap MAP_ANONYMOUS elsewhere). nullptr when it cannot be had.
void* ram_alloc(uint64_t bytes);
void ram_free(void* p, uint64_t bytes);

/// A bounded cache of table rows: 8-way set-associative, CLOCK replacement with a 2-bit use counter per way (a hit
/// raises it to at most 3; the set's hand passes over and lowers the used ones, and takes the first at 0). A key is
/// row + 1, so the zeroed memory is an empty cache and nothing is touched up front.
/// NOT THREAD-SAFE: PleReader calls it under its own lock.
class ClockRowCache {
public:
    static constexpr uint32_t WAYS = 8;
    ClockRowCache() = default;
    ~ClockRowCache();
    ClockRowCache(const ClockRowCache&) = delete;
    ClockRowCache& operator=(const ClockRowCache&) = delete;

    /// `rows` slots (rounded down to whole sets of 8; 0 = no cache), `row_bytes` each; `lock` keeps it in RAM
    /// (lock_resident; a failed lock is reported in `note` and the cache is kept, pageable). False when the memory
    /// cannot be had (`note` says so; the cache is then empty).
    bool init_rows(uint64_t rows, uint32_t row_bytes, bool lock, std::string& note);
    /// The same, sized in bytes (`clock_cache_bytes_per_row` a row).
    bool init_bytes(uint64_t bytes, uint32_t row_bytes, bool lock, std::string& note);
    void reset();

    /// The row's bytes, or nullptr; a hit counts as a use.
    const uint8_t* lookup(uint32_t row);
    bool contains(uint32_t row) const;
    void insert(uint32_t row, const uint8_t* bytes);

    uint64_t capacity() const { return sets_ * WAYS; }
    uint64_t size() const { return used_; }
    uint64_t bytes() const { return mem_bytes_; }
    bool locked() const { return locked_; }

private:
    uint64_t set_of(uint32_t row) const;
    uint64_t sets_ = 0;
    uint32_t rb_ = 0;
    uint32_t* keys_ = nullptr;   ///< sets * WAYS: row + 1, 0 = empty
    uint32_t* clock_ = nullptr;  ///< per set: bits 0-15 the ways' 2-bit counters, bits 16-18 the hand
    uint8_t* data_ = nullptr;    ///< sets * WAYS * row bytes
    void* mem_ = nullptr;
    uint64_t mem_bytes_ = 0;
    uint64_t used_ = 0;
    bool locked_ = false;
};

/// The whole table in RAM (--ple-ram full): an anonymous buffer filled in the background by sequential unbuffered
/// reads of `piece` bytes, `inflight` at a time, from its own handle on the file; then locked. A row is served once
/// every piece its bytes span has landed (an acquire load per piece; nothing writes a piece after it has landed), so
/// readers never wait for the fill and never see a half-written row. Thread-safe for any number of readers.
class PleRamTable {
public:
    PleRamTable() = default;
    ~PleRamTable();
    PleRamTable(const PleRamTable&) = delete;
    PleRamTable& operator=(const PleRamTable&) = delete;

    /// Allocate the buffer and start the fill thread. False (and `err`) when the buffer cannot be allocated or the
    /// file opened. `piece_delay_us` holds every piece back that long (tests: a fill that races the readers).
    /// `log`: one line on stderr when the fill ends (how long it took, locked or not, or why it failed).
    bool start(const std::string& path, uint64_t table_offset, uint64_t n_rows, uint32_t row_bytes, std::string& err,
               uint32_t piece = 16u << 20, uint32_t inflight = 8, double piece_delay_us = 0, bool lock = true,
               bool log = false);
    /// Stop the fill (waits for its reads in flight) and free the buffer. Readers must be gone.
    void stop();

    /// Row `r`'s bytes once they have landed, else nullptr (also for r >= rows).
    const uint8_t* row(uint32_t r) const {
        if (pieces_ == nullptr || r >= n_rows_) return nullptr;
        const uint64_t a = pad_ + (uint64_t) r * rb_, p0 = a / piece_, p1 = (a + rb_ - 1) / piece_;
        if (!pieces_[p0].load(std::memory_order_acquire) || !pieces_[p1].load(std::memory_order_acquire)) return nullptr;
        return buf_ + a;
    }
    bool started() const { return buf_ != nullptr; }
    bool ready() const { return done_.load(std::memory_order_acquire) && !failed_; }
    bool finished() const { return done_.load(std::memory_order_acquire); }   ///< the fill ended (ready or failed)
    /// Wait until the fill ends, at most `timeout_s`; true when it is ready.
    bool wait(double timeout_s) const;
    uint64_t bytes() const { return buf_bytes_; }
    uint64_t filled_bytes() const { return filled_.load(std::memory_order_relaxed); }
    /// After `finished()`: seconds the fill took, whether the buffer is locked, and a note (the lock's, or the error).
    double fill_seconds() const { return fill_s_; }
    bool locked() const { return locked_; }
    bool failed() const { return failed_; }
    const std::string& note() const { return note_; }

private:
    void fill(std::string path, double piece_delay_us, bool lock, bool log);
    uint8_t* buf_ = nullptr;
    uint64_t buf_bytes_ = 0;
    uint64_t pad_ = 0;            ///< row 0's offset inside the buffer (the table's offset within its first page)
    uint64_t file_base_ = 0;      ///< file offset of buf_[0] (page-aligned)
    uint64_t n_rows_ = 0;
    uint32_t rb_ = 0;
    uint64_t piece_ = 16u << 20;
    uint32_t inflight_ = 8;
    std::atomic<uint8_t>* pieces_ = nullptr;
    uint64_t n_pieces_ = 0;
    std::atomic<uint64_t> filled_{0};
    std::atomic<bool> done_{false};
    std::atomic<bool> stop_{false};
    bool failed_ = false;         // written by the fill before `done_` (release)
    bool locked_ = false;
    double fill_s_ = 0;
    std::string note_;
    std::thread thread_;
};

}  // namespace strata::ngram
