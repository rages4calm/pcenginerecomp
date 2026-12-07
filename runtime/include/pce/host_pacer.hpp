#pragma once
#include <algorithm>
#include <cstdint>
#include <limits>
#include <optional>

namespace pce {
enum class PaceReset { none, initial, paused, guest_backwards, wall_backwards, guest_jump, target_overflow, late };
struct PaceDecision {
    std::uint64_t wait_ns=0, lateness_ns=0;
    PaceReset reset=PaceReset::none;
};

// Host presentation policy only. The caller supplies the completed guest tick
// and a monotonic wall clock. No guest state, PCM, audio queue or clock is edited.
class HostPacer {
    bool anchored_=false;
    std::uint64_t anchor_tick_=0,anchor_ns_=0,last_tick_=0,last_ns_=0;
    std::uint64_t late_tolerance_ns_=0;
    unsigned speed_=1;
    PaceDecision rebase(std::uint64_t ticks,std::uint64_t now,PaceReset reason,std::uint64_t late=0) {
        anchored_=true;anchor_tick_=last_tick_=ticks;anchor_ns_=last_ns_=now;
        return {0,late,reason};
    }
public:
    static constexpr std::uint64_t master_clock=21477273,second_ns=1000000000,max_wait_ns=second_ns/10;
    void reset() {anchored_=false;}
    // Fast-forward (#148): guest time runs `speed` times faster than wall time.
    // A change re-anchors, so neither direction bursts or stalls.
    void set_speed(unsigned speed) {
        if(speed<1 || speed>16)speed=1;
        if(speed!=speed_){speed_=speed;anchored_=false;}
    }
    unsigned speed() const {return speed_;}
    // VSync presents (#154) can finish a little after a frame's deadline. Up to
    // this much lateness is caught up by the next frames instead of discarded
    // by a rebase, so guest time keeps up with wall time. Zero (the default and
    // the reference path) rebases on any lateness, as before.
    void set_late_tolerance(std::uint64_t ns) {late_tolerance_ns_=ns;}
    // The guest tick that wall time `now` corresponds to, or nothing before the
    // first anchor. Host-only: used to place a display present between frames.
    std::optional<std::uint64_t> guest_ticks_at(std::uint64_t now) const {
        if(!anchored_ || now<anchor_ns_)return std::nullopt;
        const auto elapsed=(now-anchor_ns_)*speed_;
        return anchor_tick_+(elapsed/second_ns)*master_clock+(elapsed%second_ns)*master_clock/second_ns;
    }
    PaceDecision plan(std::uint64_t ticks,std::uint64_t now,bool paused=false) {
        if(!anchored_)return rebase(ticks,now,PaceReset::initial);
        if(paused)return rebase(ticks,now,PaceReset::paused);
        if(ticks<last_tick_)return rebase(ticks,now,PaceReset::guest_backwards);
        if(now<last_ns_)return rebase(ticks,now,PaceReset::wall_backwards);
        last_tick_=ticks;last_ns_=now;
        const auto delta=ticks-anchor_tick_;
        if(delta/master_clock>3600)return rebase(ticks,now,PaceReset::guest_jump);
        const auto elapsed=((delta/master_clock)*second_ns+(delta%master_clock)*second_ns/master_clock)/speed_;
        if(elapsed>std::numeric_limits<std::uint64_t>::max()-anchor_ns_)
            return rebase(ticks,now,PaceReset::target_overflow);
        const auto target=anchor_ns_+elapsed;
        // Missing a completed-frame deadline is host time that cannot be
        // recovered by bursting old PCM into a bounded real-time audio stream.
        if(now>target) {
            if(now-target<=late_tolerance_ns_)return {0,now-target,PaceReset::none};
            return rebase(ticks,now,PaceReset::late,now-target);
        }
        return {std::min(target-now,max_wait_ns),0,PaceReset::none};
    }
};

// When to present on a display-paced schedule (#154). Presents use VSync, so
// one issued just before a vblank blocks until it, and its return time is that
// vblank. The next present is due `margin` before the following one; a present
// that did not block (the swap chain had room) still returns soon after the
// call, and the next vblank is re-learned from whichever present blocks next.
class PresentClock {
    std::uint64_t period_ns_=0,margin_ns_=0,lead_ns_=0,vblank_ns_=0,last_shown_ns_=0,skipped_ns_=0;
    unsigned unblocked_=0;
    bool known_=false;
public:
    PresentClock(std::uint64_t period_ns=0,std::uint64_t margin_ns=0) {set_period(period_ns,margin_ns);}
    void set_period(std::uint64_t period_ns,std::uint64_t margin_ns) {
        period_ns_=period_ns;margin_ns_=std::min(margin_ns,period_ns/2);known_=false;unblocked_=0;last_shown_ns_=0;
    }
    std::uint64_t period_ns() const {return period_ns_;}
    // Time the caller spends drawing a present's image before the present
    // call. A present becomes due that much earlier, so a slow renderer still
    // reaches the present call before its vblank. Capped at half a refresh:
    // a longer lead presents while the previous image is still queued, so the
    // present call waits most of a refresh and starves emulation (measured: a
    // 9 ms renderer at 75 Hz kept every refresh with this cap, 15% without).
    void set_lead(std::uint64_t lead_ns) {
        const auto room=period_ns_/2;
        lead_ns_=std::min(lead_ns,room);
    }
    std::uint64_t lead_ns() const {return lead_ns_;}
    void reset() {known_=false;unblocked_=0;last_shown_ns_=0;skipped_ns_=0;}
    // The caller has nothing new for the coming refresh (#162): the display
    // keeps showing the last image by itself, so no present is needed. The
    // refresh is marked handled: due() stays false until its vblank (or half
    // a refresh before the clock has locked).
    void skip(std::uint64_t now) {skipped_ns_=known_ ? next_vblank(now):now+period_ns_/2;}
    // A present is due once the next vblank is no more than margin + lead away.
    bool due(std::uint64_t now) const {
        if(!period_ns_ || now<skipped_ns_)return false;
        return !known_ || now+margin_ns_+lead_ns_>=next_vblank(now);
    }
    // The vblank the next present will be shown at.
    std::uint64_t next_vblank(std::uint64_t now) const {
        if(!known_ || !period_ns_ || now<vblank_ns_)return known_ ? vblank_ns_+period_ns_:now;
        return vblank_ns_+((now-vblank_ns_)/period_ns_+1)*period_ns_;
    }
    // Wall time until the next present is due (0 when due now).
    std::uint64_t until_due(std::uint64_t now) const {
        if(due(now))return 0;
        return next_vblank(now)-margin_ns_-lead_ns_-now;
    }
    // Record a present: `before` and `after` bracket the present call. One
    // that blocked for at least half the margin returned at a vblank.
    // Returns the refreshes skipped since the previous present (#154): how many
    // vblanks passed with no present at all, for example because the host was
    // busy past a due time. Not counted across a reset (pause) or before lock.
    std::uint64_t presented(std::uint64_t before,std::uint64_t after) {
        const bool blocked=after-before>=margin_ns_/2;
        // The refresh this present lands on: the vblank it blocked to, or the
        // next one after the call when the swap chain took it at once.
        const auto shown=known_ ? (blocked ? after:next_vblank(before)):0;
        // Until a present has blocked, presents are due back to back: the
        // second fills the swap chain and blocks to a vblank. A driver that
        // never blocks is accepted after three presents rather than spinning.
        // Only before the lock: afterwards a present that did not block
        // returned at no vblank, and taking it as one shifts the whole schedule
        // later (it did, by 3.7 ms every third present, losing ~6 refreshes/s).
        if(blocked || (!known_ && ++unblocked_>=3)) {vblank_ns_=after;known_=true;unblocked_=0;}
        std::uint64_t missed=0;
        if(shown && last_shown_ns_ && shown>last_shown_ns_ && period_ns_) {
            const auto refreshes=(shown-last_shown_ns_+period_ns_/2)/period_ns_;
            if(refreshes>1)missed=refreshes-1;
        }
        if(shown)last_shown_ns_=shown;
        return missed;
    }
};

// Running cost of display presents (#162, #165, #207), kept as two parts: a
// plain present (drawing, uploading and the present call) and the extra time
// an in-between image takes the renderer. One combined average let in-between
// presents (about 3x a plain one) price out plain ones too, so a guest a few
// ms behind deferred whole refreshes and guest frames were never shown (#207,
// presents fell below guest frames at 75 Hz). Priced apart, a refresh that
// cannot afford an in-between still shows the guest frame plainly.
class PresentBudget {
    std::uint64_t plain_ns_=0,between_ns_=0;
    // Running average (1/8 weight). #165: one outlier must not dominate; the
    // first sample is capped at `first_cap`, later ones at twice the estimate
    // plus 1 ms.
    static void sample(std::uint64_t& average,std::uint64_t value,std::uint64_t first_cap) {
        const auto capped=average ? std::min(value,2*average+1000000):std::min(value,first_cap);
        average=average ? average-average/8+capped/8:capped;
    }
public:
    std::uint64_t plain_ns() const {return plain_ns_;}
    // The in-between renderer's own average time, without the plain part.
    std::uint64_t between_average_ns() const {return between_ns_;}
    // What an in-between present costs: a plain present plus the renderer's
    // average and a quarter of it for variation.
    std::uint64_t between_ns() const {return plain_ns_+between_ns_+between_ns_/4;}
    void plain_sample(std::uint64_t cost,std::uint64_t refresh_ns) {sample(plain_ns_,cost,refresh_ns);}
    void between_sample(std::uint64_t cost,std::uint64_t refresh_ns) {sample(between_ns_,cost,refresh_ns);}
    // #165: an estimate must recover without a present to re-measure it.
    // Each held-back refresh shrinks it by 1/8, so the present it priced out
    // is tried again within a few refreshes and its real cost measured.
    void decline_plain() {plain_ns_-=plain_ns_/8;}
    void decline_between() {between_ns_-=between_ns_/8;}
};
} // namespace pce
