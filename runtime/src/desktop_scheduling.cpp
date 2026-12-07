#include "desktop_scheduling.hpp"

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <initializer_list>

namespace pce::detail {
namespace {
// SetProcessInformation (Windows 8+) and its power-throttling class
// (Windows 10 1709+; the timer bit, Windows 11) are resolved at run time with
// the documented layout and values from processthreadsapi.h, so neither the
// headers' _WIN32_WINNT gate nor an older Windows stops the build or launch.
struct ThrottlingState {ULONG version,control_mask,state_mask;};
constexpr int kProcessPowerThrottling=4;  // PROCESS_INFORMATION_CLASS::ProcessPowerThrottling
constexpr ULONG kThrottlingVersion=1,kExecutionSpeed=0x1,kIgnoreTimerResolution=0x4;
using SetInfo=BOOL(WINAPI*)(HANDLE,int,LPVOID,DWORD);
using AvSet=HANDLE(WINAPI*)(LPCWSTR,LPDWORD);
using AvRevert=BOOL(WINAPI*)(HANDLE);
// avrt.dll is loaded at run time: no import library is needed, and a system
// without MMCSS simply keeps normal scheduling.
HMODULE avrt() {
    static const HMODULE module=LoadLibraryExW(L"avrt.dll",nullptr,LOAD_LIBRARY_SEARCH_SYSTEM32);
    return module;
}
}
HostScheduling raise_host_scheduling() {
    HostScheduling result;
    // Opt out (ControlMask set, StateMask clear) of both mechanisms. With
    // them on, Windows 11 may run an unfocused window's threads on E-cores
    // at reduced speed and ignore its 1 ms timer request when occluded,
    // which is when the owner's sessions fell behind (#207).
    // Windows 10 predates the timer bit and may refuse the whole call for it,
    // so execution speed alone is tried next.
    if(const auto kernel=GetModuleHandleW(L"kernel32.dll"))
        if(const auto set=reinterpret_cast<SetInfo>(reinterpret_cast<void*>(GetProcAddress(kernel,"SetProcessInformation"))))
            for(const ULONG mask:{kExecutionSpeed|kIgnoreTimerResolution,kExecutionSpeed}) {
                ThrottlingState state{kThrottlingVersion,mask,0};
                if(set(GetCurrentProcess(),kProcessPowerThrottling,&state,sizeof(state))) {
                    result.power_throttling_opt_out=true;break;
                }
            }
    if(const auto module=avrt()) {
        if(const auto set=reinterpret_cast<AvSet>(reinterpret_cast<void*>(GetProcAddress(module,"AvSetMmThreadCharacteristicsW")))) {
            DWORD index=0;
            result.mmcss=set(L"Games",&index);
            result.mmcss_games=result.mmcss!=nullptr;
        }
    }
    return result;
}
void restore_host_scheduling(HostScheduling& scheduling) {
    if(!scheduling.mmcss)return;
    if(const auto module=avrt())
        if(const auto revert=reinterpret_cast<AvRevert>(reinterpret_cast<void*>(GetProcAddress(module,"AvRevertMmThreadCharacteristics"))))
            revert(scheduling.mmcss);
    scheduling.mmcss=nullptr;scheduling.mmcss_games=false;
}
} // namespace pce::detail
#else
namespace pce::detail {
HostScheduling raise_host_scheduling() {return {};}
void restore_host_scheduling(HostScheduling&) {}
} // namespace pce::detail
#endif
