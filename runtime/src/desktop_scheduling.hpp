#pragma once
// Host thread scheduling for the desktop window (#207). Private to the
// desktop host; kept apart so <windows.h> stays out of the other sources.

namespace pce::detail {
struct HostScheduling {
    // Windows: the process opted out of power throttling (EcoQoS execution
    // speed and timer-resolution coarsening), so an unfocused or occluded
    // window keeps P-cores and 1 ms timers.
    bool power_throttling_opt_out=false;
    // Windows: the calling thread joined the MMCSS "Games" task.
    bool mmcss_games=false;
    void* mmcss=nullptr;  // The MMCSS task handle, for the revert.
};
// Call on the thread that emulates, paces and presents. Failures are not
// errors: scheduling is a host preference, and the guest never depends on it.
HostScheduling raise_host_scheduling();
// Leaves the MMCSS task. The process-wide throttling choice stays for the
// life of the process (it is harmless and other hosts may rely on it).
void restore_host_scheduling(HostScheduling&);
} // namespace pce::detail
