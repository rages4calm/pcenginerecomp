#pragma once
#include <vector>
#include "pce/desktop_input.hpp"
#include "pce/video.hpp"
#include "pce/shader_parameters.hpp"
#include "pce/display_palette.hpp"
#include "pce/presentation_effects.hpp"
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <string>

namespace pce {
enum class DisplayMode { integer, square, four_three, sixteen_nine };
enum class DisplayFilter { nearest, linear };
enum class DisplayShader { off, sharp, crt, smooth, lcd, mono, crt_mask };

struct DesktopExtent {
    unsigned width=0, height=0;
    bool operator==(const DesktopExtent&) const=default;
};

struct DesktopOptions {
    std::string title="PC Engine Recomp — development host";
    unsigned scale=3;
    bool hidden=false;
    bool paced=true;
    DisplayMode display_mode=DisplayMode::integer;
    DisplayFilter display_filter=DisplayFilter::nearest;
    bool fullscreen=false;
    DisplayShader display_shader=DisplayShader::off;
    std::string input_profile;
    ShaderParameters shader_parameters;
    PresentationEffectSettings effect_settings;
    // #200: the window and taskbar icon, a .png, .bmp or .ico file (largest
    // .ico frame). Empty keeps the platform default.
    std::string window_icon;
    // Presentation-only VCE palette for displayed frames (never guest frames).
    std::optional<DisplayPalette> display_palette;
    // #154. vsync: presents wait for the display's vblank (no tearing); the
    // guest is still paced by its own clock. display_paced: present once per
    // display refresh (implies vsync and requires pacing); see pace().
    bool vsync=false;
    bool display_paced=false;
};
enum class DisplayPresent { interpolated, latest, repeated };
struct DesktopSettings {
    unsigned width=256, height=240;
    bool fullscreen=false;
    DisplayMode mode=DisplayMode::integer;
    DisplayFilter filter=DisplayFilter::nearest;
    bool operator==(const DesktopSettings&) const=default;
};
struct DesktopStats {
    std::uint64_t presented=0, polls=0, pacing_resets=0;
    std::uint64_t pacing_late_rebases=0,pacing_last_lateness_ns=0,pacing_max_lateness_ns=0,pacing_discontinuities=0;
    std::uint64_t focus_losses=0, gamepad_connections=0, resize_events=0;
    std::uint64_t keyboard_events=0, gamepad_events=0, input_pulses=0;
    std::uint64_t unmapped_key_down=0;
    std::uint32_t last_unmapped_scancode=0;
    std::uint64_t presentation_sequence=0, presentation_ticks=0, presentation_epoch=0;
    bool effect_temporal=false;
    PresentationBreak effect_reason=PresentationBreak::first_frame;
    // Display-paced presents (#154): each display present showed an image
    // interpolated between two guest frames, a guest frame's image for the
    // first time, or the same image again.
    std::uint64_t display_presents=0, display_interpolated=0, display_latest=0, display_repeated=0;
    std::uint64_t display_present_max_ns=0;  // Longest present call (VSync wait included).
    // Refreshes that got no present and no skip (the host was busy past a due
    // time): refreshes elapsed while running minus those handled, exactly.
    // And where a display present's time goes: uploading and drawing
    // the image, and the present call itself (mostly the VSync wait).
    std::uint64_t display_missed=0, display_upload_ns=0, display_present_ns=0;
    std::uint64_t display_lead_ns=0;  // Current render lead of the schedule.
    // Refreshes whose due present was held back at least once because the
    // guest could not afford it (#162; it may still have presented later in
    // the same refresh), and the running cost of one plain present (upload,
    // drawing and the present call; an in-between image is priced apart). Refreshes with nothing new are skipped, not presented,
    // and counted as repeated.
    std::uint64_t display_deferred=0, display_cost_ns=0;
    // Refreshes that could afford a plain present but not an in-between
    // image, so they showed the guest frame plainly (#207).
    std::uint64_t display_between_declined=0;
    // Windows: the process opted out of power throttling (EcoQoS and timer
    // coarsening), and the main thread joined the MMCSS "Games" task (#207).
    bool power_throttling_opt_out=false, mmcss_games=false;
};

// Main-thread presentation/input only. No guest clock, controller latch, memory,
// persistence or simulation state is modified by this optional SDL3 adapter.
class DesktopHost {
public:
    explicit DesktopHost(const DesktopOptions& options={});
    ~DesktopHost();
    DesktopHost(const DesktopHost&)=delete;
    DesktopHost& operator=(const DesktopHost&)=delete;
    bool poll();
    bool paused() const;
    std::uint16_t buttons(unsigned slot=0) const;
    // Clear host-held keyboard state and pending two-frame taps after a
    // checkpoint restore. Live gamepad state is sampled afresh on next poll.
    void reset_input();
    // Hotkeys (#148), all opt-in through the input profile. Fast-forward is a
    // hold; the others are events since the last call, in order.
    bool fast_forward_held() const;
    void set_speed(unsigned speed);  // 1 = real time; up to 16.
    const DesktopHotkeys& hotkeys() const;
    // Writes the presented frame as a new PNG file (never replaces one).
    void save_screenshot(const std::string& new_path);
    std::vector<DesktopHotkey> take_hotkeys();
    // In-game menu (#172). While menu mode is on, keyboard and gamepad input
    // become navigation keys (arrows/d-pad, Enter/Space/A confirm, Escape/
    // Backspace/B/Start back) and nothing reaches the guest; Escape no longer
    // quits. Turning it off blocks keys and buttons still held until released.
    void set_menu_mode(bool on);
    bool menu_mode() const;
    std::vector<DesktopMenuKey> take_menu_keys();
    // The device of the most recent menu key, button or menu hotkey (#174).
    DesktopMenuInput menu_input() const;
    // Show a finished menu image (drawn by the port), or the host's own overlay
    // over `background`. Neither counts as a guest-frame present.
    void present_menu_image(const VideoFrame& image);
    // A short note drawn over the picture (e.g. "MARKED 3") for a while; it
    // never pauses play or changes the guest image.
    void show_notice(const std::string& text, unsigned milliseconds=2000);
    // #200: whether the platform accepted DesktopOptions::window_icon.
    bool window_icon_set() const;
    struct MenuOverlayRow { std::string section, label, value, help; bool selected=false, next_launch=false, action=false, changed=false; };
    void present_menu_overlay(const VideoFrame& background, const std::string& title,
                              const std::vector<MenuOverlayRow>& rows, std::uint64_t refresh);
    // Fullscreen on or off at once, without the confirmation prompt (the menu
    // is the confirmation).
    void set_fullscreen(bool on);
    // After a quick load: keys and buttons still held reach the guest only
    // after release (a held key is re-read only from its next press).
    void block_held_input();
    bool checkpoint_input_quiescent() const;
    // Publish once per newly completed guest frame. Fresh input pulses survive
    // two such boundaries so same-poll taps span one complete guest frame.
    // Consumer renderers may supply RGB frames of up to 16 Mi pixels.
    void present(const VideoFrame&);
    void present(const VideoFrame&, const PresentationStamp&);
    // Display-paced (#154): the guest frame completed (input pulses age as in
    // present()), but its image is shown later on the display schedule.
    void guest_frame_completed();
    // Replace the presented image without advancing input pulse lifetime.
    void redraw(const VideoFrame&);
    void redraw(const VideoFrame&, const PresentationStamp&);
    DesktopExtent drawable_size() const;
    void resize_window(unsigned width, unsigned height);
    // Host wall-clock confirmation, independent of guest pacing/pauses.
    void preview_display(const DesktopSettings&, unsigned timeout_ms=10000);
    void confirm_display();
    void cancel_display();
    bool display_change_pending() const;
    DesktopSettings display_settings() const;
    std::string renderer_backend() const;
    void set_shader_parameters(const ShaderParameters&);
    // Host-only RGB effects. Temporal persistence requires an explicit completed
    // guest-frame stamp; legacy unstamped calls support stateless softness only.
    void set_effect_settings(const PresentationEffectSettings&);
    PresentationEffectSettings effect_settings() const;
    // Call on completed guest frames. Wall time never changes guest ticks.
    // Display-paced: while waiting for the frame's deadline, `display_present`
    // is called whenever a display present is due, and must present once.
    void pace(std::uint64_t guest_ticks, const std::function<void()>& display_present={});
    // Display-paced presents (#154). display_present_due() is cheap enough to
    // poll between guest instructions. It is true only when a present is due
    // AND the guest, at `guest_ticks`, is ahead of wall time by at least what a
    // present costs (#162): the guest keeps its clock first, and a refresh it
    // cannot afford shows the previous image (counted as deferred).
    // display_guest_ticks() is the guest time at the vblank the next present
    // will be shown at, or nothing until paced.
    bool display_paced() const;
    double display_refresh_hz() const;
    bool display_present_due(std::uint64_t guest_ticks);
    std::optional<std::uint64_t> display_guest_ticks() const;
    // After display_present_due() (or a present inside pace()) found a plain
    // present affordable: whether an in-between image also fits (#207). When
    // not, show the guest frame plainly rather than defer the refresh and
    // drop guest frames from the screen. Counted as between_declined.
    bool display_between_affordable();
    // Present a new image (frame and stamp), or the current image again
    // (nullptr, for DisplayPresent::repeated), on the display schedule.
    // render_ns: how long the caller spent drawing this image; the schedule
    // starts later presents that much earlier (a running average).
    void present_display(const VideoFrame*, const PresentationStamp*, DisplayPresent, std::uint64_t render_ns=0);
    // Nothing new to show on the coming refresh: no present call at all (the
    // display repeats the last image by itself). Counted as repeated.
    void skip_display_refresh();
    void reset_pacing(); // A debugger pause must not create wall-time catch-up.
    // Actual SDL render-target RGB, including the letterbox. Redraw/read occurs
    // before present, as SDL requires. At most four million output pixels;
    // screenshots allow the display limit of 16 Mi, for 4K and ultrawide.
    VideoFrame readback(unsigned max_pixels=4194304);
    void capture(const std::string& new_path);
    std::uint32_t window_id() const;
    const DesktopStats& stats() const;
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
} // namespace pce
