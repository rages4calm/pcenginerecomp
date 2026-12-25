#include "pce/desktop.hpp"
#include "pce/desktop_input.hpp"
#include "pce/host_pacer.hpp"
#include "desktop_scheduling.hpp"
#include "pce/runtime.hpp"
#include <SDL3/SDL.h>
#if SDL_VERSION_ATLEAST(3,4,0)
#include "pce/display_shader_data.hpp"
#endif
#include <algorithm>
#include <array>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <limits>
#include <memory>
#include <optional>

namespace pce {
namespace {
constexpr std::uint64_t SECOND_NS=1000000000;
constexpr unsigned MAX_CAPTURE_PIXELS=4194304;
constexpr unsigned MAX_DISPLAY_PIXELS=16*1024*1024;
void checked(bool good,const char* operation) {
    if(!good) throw Fault(std::string(operation)+": "+SDL_GetError());
}
}
struct DesktopHost::Impl {
    SDL_Window* window=nullptr;
    SDL_Renderer* renderer=nullptr;
    SDL_Texture* texture=nullptr;
    std::array<SDL_Gamepad*,5> gamepads{};
    DesktopInputProfile input;
    unsigned width=0,height=0;
    bool initialized=false,quit=false,paused=false,focused=false,paced=true;
    std::array<bool,SDL_SCANCODE_COUNT> keys{};
    std::array<std::array<unsigned,12>,5> keyboard_pending{},gamepad_pending{};
    std::array<std::uint16_t,5> pressed{};
    HostPacer pacer;
    PresentClock present_clock;
    PresentBudget budget;
    std::uint64_t deferred_vblank=0;
    std::uint64_t afford_ticks=0;  // Guest ticks of the last refresh judged affordable.
    // Missed refreshes, counted exactly: refreshes that elapsed while display
    // pacing ran unpaused, minus the ones handled by a present or a skip. The
    // old count was predicted from vblank estimates and overcounted (presents
    // plus missed exceeded the refresh rate). A pause ends the interval.
    std::uint64_t refresh_active_ns=0,refresh_since_ns=0,refreshes_handled=0;
    void refresh_handled(std::uint64_t now) {
        if(refresh_since_ns && now>refresh_since_ns) {
            refresh_active_ns+=now-refresh_since_ns;
            ++refreshes_handled;
        }
        refresh_since_ns=now;
        const auto period=present_clock.period_ns();
        const auto elapsed=period ? refresh_active_ns/period:0;
        stats.display_missed=elapsed>refreshes_handled ? elapsed-refreshes_handled:0;
    }
    bool display_paced=false;
    // #162: a present may run only when the guest, after it, would be at most
    // kDisplayLagNs behind wall time. The pacer's late tolerance lets the next
    // frames catch that up, so presents use spare time and the guest keeps its
    // clock. Measured on the widescreen example at 74.97 Hz: 4 ms gave the most
    // interpolated presents (0 and 8 ms fewer). A refresh the guest cannot
    // afford keeps showing the previous image.
    static constexpr std::uint64_t kDisplayLagNs=4000000;
    bool fits(std::uint64_t now,std::uint64_t guest_ticks,std::uint64_t cost) const {
        const auto end=now+cost;
        const auto wall=pacer.guest_ticks_at(end>kDisplayLagNs ? end-kDisplayLagNs:0);
        return !wall || guest_ticks>=*wall;
    }
    // Priced as a plain present (#207); whether an in-between also fits is
    // decided separately by between_affordable().
    bool afford_present(std::uint64_t now,std::uint64_t guest_ticks) {
        if(fits(now,guest_ticks,budget.plain_ns())) {afford_ticks=guest_ticks;return true;}
        // Counted once per refresh; it may still present later in the window.
        const auto vblank=present_clock.next_vblank(now);
        if(vblank!=deferred_vblank) {
            deferred_vblank=vblank;++stats.display_deferred;
            // #165: the estimate must recover without a present to re-measure
            // it (a one-off 48 ms first present once froze the screen for a
            // whole run). Each deferred refresh shrinks it by 1/8, so a
            // present becomes affordable within a few refreshes and its real
            // cost is measured again.
            budget.decline_plain();stats.display_cost_ns=budget.plain_ns();
        }
        return false;
    }
    double refresh_hz=0;
    std::string title;
    DesktopStats stats;
    DisplayMode display_mode=DisplayMode::integer;
    SDL_ScaleMode filter=SDL_SCALEMODE_NEAREST;
    std::optional<DesktopSettings> display_backup;
    std::uint64_t display_deadline=0;
    bool maximize_again=false;  // F11 left a maximized window for fullscreen.
    ShaderParameters shader_parameters;
    PresentationEffectSettings effect_settings;
    std::optional<DisplayPalette> display_palette;
    std::vector<std::uint8_t> paletted;  // Reused upload buffer for display_palette.
    // Host-only frame history, bounded by the same RGB extent as presentation.
    // The gap bound rejects discontinuities; it does not assume a refresh rate.
    PresentationEffects effects{UINT64_C(1)<<22};
    std::optional<VideoFrame> effect_source;
    std::optional<PresentationStamp> effect_stamp;
    bool effect_has_timing=false;
    DisplayShader effect=DisplayShader::off;
    std::array<bool,SDL_SCANCODE_COUNT> confirmation_keys{};
    // Hotkeys (#148).
    std::vector<DesktopHotkey> hotkey_events;
    bool menu_mode=false;
    std::vector<DesktopMenuKey> menu_keys;
    DesktopMenuInput menu_input=DesktopMenuInput::keyboard;
    void note_pad(SDL_Gamepad* pad) {
        if(!pad)return;
        switch(SDL_GetGamepadType(pad)) {
        case SDL_GAMEPAD_TYPE_XBOX360:case SDL_GAMEPAD_TYPE_XBOXONE:menu_input=DesktopMenuInput::xbox;break;
        case SDL_GAMEPAD_TYPE_PS3:case SDL_GAMEPAD_TYPE_PS4:case SDL_GAMEPAD_TYPE_PS5:menu_input=DesktopMenuInput::playstation;break;
        case SDL_GAMEPAD_TYPE_NINTENDO_SWITCH_PRO:case SDL_GAMEPAD_TYPE_NINTENDO_SWITCH_JOYCON_LEFT:
        case SDL_GAMEPAD_TYPE_NINTENDO_SWITCH_JOYCON_RIGHT:case SDL_GAMEPAD_TYPE_NINTENDO_SWITCH_JOYCON_PAIR:
            menu_input=DesktopMenuInput::nintendo;break;
        default:menu_input=DesktopMenuInput::gamepad;break;
        }
    }
    bool ff_key=false,ff_pad=false,modifier_down=false,combo_used=false;
    std::array<bool,34> control_down{};
    std::array<std::uint32_t,5> blocked_buttons{};  // Held through a load: masked until released.
    int hotkey_slot=-1;
    DesktopExtent windowed_extent{256,240};
#if SDL_VERSION_ATLEAST(3,4,0)
    SDL_GPUDevice* gpu=nullptr;
    SDL_GPUShader* shader=nullptr;
    SDL_GPURenderState* shader_state=nullptr;
    unsigned pixel_scale=1;  // Of the uploaded image (#176)
#endif
    void pulse(std::array<unsigned,12>& pending,std::uint16_t mask) {
        // An event can arrive just before a frame completes. Two boundaries
        // preserve one full subsequent frame even if down/up share this poll.
        for(unsigned n=0;n<pending.size();++n)if(mask&(1u<<n))pending[n]=2;
        if(mask)++stats.input_pulses;
    }
    std::uint16_t key_mask(unsigned slot,SDL_Scancode key) const {
        return key>=0 && static_cast<unsigned>(key)<input.slots[slot].keyboard.size() ? input.slots[slot].keyboard[key]:0;
    }
    void clear_pending() {for(auto* source:{&keyboard_pending,&gamepad_pending})for(auto& slot:*source)slot.fill(0);}
    void completed_frame() {
        for(auto* pending:{&keyboard_pending,&gamepad_pending})
            for(auto& slot:*pending)for(auto& frames:slot)if(frames)--frames;
    }
    std::uint16_t pulse_mask(unsigned slot) const {
        std::uint16_t value=0;
        for(unsigned n=0;n<keyboard_pending[slot].size();++n)
            if(keyboard_pending[slot][n] || gamepad_pending[slot][n])value|=1u<<n;
        return value;
    }
    detail::HostScheduling scheduling;
    ~Impl() {
        detail::restore_host_scheduling(scheduling);
        for(auto* gamepad:gamepads)if(gamepad)SDL_CloseGamepad(gamepad);
#if SDL_VERSION_ATLEAST(3,4,0)
        if(gpu && renderer) {
            SDL_FlushRenderer(renderer);
            SDL_WaitForGPUIdle(gpu);
        }
#endif
        if(texture)SDL_DestroyTexture(texture);
#if SDL_VERSION_ATLEAST(3,4,0)
        if(shader_state)SDL_DestroyGPURenderState(shader_state);
        if(shader)SDL_ReleaseGPUShader(gpu,shader);
#endif
        if(renderer)SDL_DestroyRenderer(renderer);
#if SDL_VERSION_ATLEAST(3,4,0)
        if(gpu)SDL_DestroyGPUDevice(gpu);
#endif
        if(window)SDL_DestroyWindow(window);
        if(initialized)SDL_QuitSubSystem(SDL_INIT_VIDEO|SDL_INIT_GAMEPAD);
    }
    void open_gamepad() {
        for(unsigned slot=0;slot<gamepads.size();++slot) {
            auto*& gamepad=gamepads[slot];
            if(gamepad && !SDL_GamepadConnected(gamepad)) {
                SDL_CloseGamepad(gamepad);gamepad=nullptr;gamepad_pending[slot].fill(0);
            }
        }
        int count=0;
        auto* ids=SDL_GetGamepads(&count);
        if(!ids)throw Fault(std::string("enumerate gamepads: ")+SDL_GetError());
        std::sort(ids,ids+count);
        for(unsigned slot=0;slot<gamepads.size();++slot) {
            const auto index=input.slots[slot].gamepad_index;
            if(gamepads[slot] || index<0 || index>=count)continue;
            const auto id=ids[index];bool assigned=false;
            for(auto* pad:gamepads)if(pad && SDL_GetGamepadID(pad)==id)assigned=true;
            if(assigned)continue;
            gamepads[slot]=SDL_OpenGamepad(id);
            if(!gamepads[slot]){SDL_free(ids);throw Fault(std::string("open selected gamepad: ")+SDL_GetError());}
            ++stats.gamepad_connections;
        }
        SDL_free(ids);
    }
    // A hotkey pad's modifier reaches the guest only as a release tap; its
    // combination buttons are withheld while the modifier is down.
    bool guest_withheld(unsigned slot,unsigned button) const {
        if(blocked_buttons[slot]&(1u<<button))return true;
        if(static_cast<int>(slot)!=hotkey_slot)return false;
        if(static_cast<int>(button)==input.hotkeys.modifier)return true;
        return modifier_down && input.hotkeys.gamepad[button]!=DesktopHotkey::none;
    }
    // Trigger hysteresis: pressed past half travel, released below a quarter.
    bool control_pressed(SDL_Gamepad* pad,unsigned control) const {
        if(control<32)return SDL_GetGamepadButton(pad,static_cast<SDL_GamepadButton>(control));
        const int value=SDL_GetGamepadAxis(pad,control==DesktopHotkeys::left_trigger ?
            SDL_GAMEPAD_AXIS_LEFT_TRIGGER:SDL_GAMEPAD_AXIS_RIGHT_TRIGGER);
        return control_down[control] ? value>8192:value>16384;
    }
    void poll_hotkey_pad() {
        for(unsigned slot=0;slot<gamepads.size();++slot) {  // Release clears a load's block.
            auto* pad=gamepads[slot];
            for(unsigned n=0;n<32;++n)
                if((blocked_buttons[slot]&(1u<<n)) && (!pad || !SDL_GetGamepadButton(pad,static_cast<SDL_GamepadButton>(n))))
                    blocked_buttons[slot]&=~(1u<<n);
        }
        auto* pad=hotkey_slot>=0 ? gamepads[static_cast<unsigned>(hotkey_slot)]:nullptr;
        const bool modifier=pad && focused && SDL_GetGamepadButton(pad,static_cast<SDL_GamepadButton>(input.hotkeys.modifier));
        bool fast=false;
        for(unsigned control=0;control<input.hotkeys.gamepad.size();++control) {
            const auto action=input.hotkeys.gamepad[control];
            if(action==DesktopHotkey::none)continue;
            const bool now=pad && focused && control_pressed(pad,control);
            if(modifier && now) {
                if(action==DesktopHotkey::fast_forward)fast=true;
                else if(!control_down[control]) {
                    if(action==DesktopHotkey::menu)note_pad(pad);
                    hotkey_events.push_back(action);
                }
                combo_used=true;
            }
            control_down[control]=now;
        }
        ff_pad=fast;
        if(modifier_down && !modifier) {
            // A clean release (no combination) is the modifier's own guest press.
            if(!combo_used && hotkey_slot>=0) {
                const auto slot=static_cast<unsigned>(hotkey_slot);
                pulse(gamepad_pending[slot],input.slots[slot].gamepad_buttons[static_cast<unsigned>(input.hotkeys.modifier)]);
            }
            combo_used=false;
        }
        modifier_down=modifier;
    }
    // The same rule for a press event, read against the modifier's live state
    // (a modifier and its combination can arrive in one poll).
    bool withheld_at_press(unsigned slot,unsigned button) const {
        if(blocked_buttons[slot]&(1u<<button))return true;
        if(static_cast<int>(slot)!=hotkey_slot)return false;
        if(static_cast<int>(button)==input.hotkeys.modifier)return true;
        auto* pad=gamepads[slot];
        return pad && input.hotkeys.gamepad[button]!=DesktopHotkey::none &&
               SDL_GetGamepadButton(pad,static_cast<SDL_GamepadButton>(input.hotkeys.modifier));
    }
    std::uint16_t gamepad_mask(unsigned slot) const {
        const auto* profile=&input.slots[slot];auto* gamepad=gamepads[slot];
        if(!gamepad || !SDL_GamepadConnected(gamepad))return 0;
        std::uint16_t value=0;
        for(unsigned n=0;n<SDL_GAMEPAD_BUTTON_COUNT;++n)
            if(SDL_GetGamepadButton(gamepad,static_cast<SDL_GamepadButton>(n)) && !guest_withheld(slot,n))
                value|=profile->gamepad_buttons[n];
        const auto deadzone=static_cast<int>(profile->deadzone);
        const int x=SDL_GetGamepadAxis(gamepad,SDL_GAMEPAD_AXIS_LEFTX);
        const int y=SDL_GetGamepadAxis(gamepad,SDL_GAMEPAD_AXIS_LEFTY);
        if(x>deadzone)value|=32;
        if(x<-deadzone)value|=128;
        if(y>deadzone)value|=64;
        if(y<-deadzone)value|=16;
        return value;
    }
    void upload(const VideoFrame& frame) {
        const auto pixels=std::uint64_t(frame.width)*frame.height;
        if(!pixels || pixels>MAX_DISPLAY_PIXELS || frame.width>8192 || frame.height>8192 ||
           frame.rgb.size()!=pixels*3)throw Fault("invalid desktop RGB frame");
        if(frame.pixel_scale<1 || frame.pixel_scale>8)throw Fault("desktop frame pixel scale requires 1..8");
        if(frame.width!=width || frame.height!=height) {
            if(texture){SDL_DestroyTexture(texture);texture=nullptr;}
            texture=SDL_CreateTexture(renderer,SDL_PIXELFORMAT_RGB24,SDL_TEXTUREACCESS_STREAMING,
                                     static_cast<int>(frame.width),static_cast<int>(frame.height));
            checked(texture!=nullptr,"create desktop streaming texture");
            checked(SDL_SetTextureScaleMode(texture,filter),"select display texture filter");
            checked(SDL_SetTextureBlendMode(texture,SDL_BLENDMODE_NONE),"disable texture blending");
            width=frame.width;height=frame.height;
        }
        const std::uint8_t* pixels_rgb=frame.rgb.data();
        if(display_palette) {
            VideoFrame shown{frame.width,frame.height,std::move(paletted),frame.pixel_scale};
            shown.rgb.assign(frame.rgb.begin(),frame.rgb.end());
            apply_display_palette(*display_palette,shown);
            paletted=std::move(shown.rgb);pixels_rgb=paletted.data();
        }
        checked(SDL_UpdateTexture(texture,nullptr,pixels_rgb,static_cast<int>(frame.width*3)),"upload desktop frame");
        if(frame.pixel_scale!=pixel_scale) {pixel_scale=frame.pixel_scale;update_shader_parameters();}
    }
    void effect_stats(const PresentationStamp* stamp, const PresentationAdmission* admission=nullptr) {
        stats.presentation_sequence=stamp ? stamp->sequence:0;
        stats.presentation_ticks=stamp ? stamp->ticks:0;
        stats.presentation_epoch=stamp ? stamp->epoch:0;
        stats.effect_temporal=admission && effect_settings.persistence && admission->interpolation;
        stats.effect_reason=admission ? admission->reason:PresentationBreak::first_frame;
    }
    void refresh_effects(bool force=false) {
        if(!effect_source || !effect_stamp)return;
        int output_width=0,output_height=0;
        checked(SDL_GetRenderOutputSize(renderer,&output_width,&output_height),"query effect drawable size");
        if(output_width<=0 || output_height<=0)return;
        if(!force && effect_stamp->width==static_cast<unsigned>(output_width) &&
           effect_stamp->height==static_cast<unsigned>(output_height))return;
        effect_stamp->width=static_cast<unsigned>(output_width);
        effect_stamp->height=static_cast<unsigned>(output_height);
        const auto result=effects.apply(*effect_source,*effect_stamp,effect_settings);
        effect_stats(effect_has_timing ? &*effect_stamp:nullptr,&result.admission);
        if(result.frame.pixel_scale==effect_source->pixel_scale)upload(result.frame);
        else {  // The effect output is a new image: keep the source's scale for the shader (#176).
            auto scaled=result.frame;scaled.pixel_scale=effect_source->pixel_scale;upload(scaled);
        }
    }
    void image(const VideoFrame& frame,const PresentationStamp* stamp) {
        const auto pixels=std::uint64_t(frame.width)*frame.height;
        if(!pixels || pixels>MAX_DISPLAY_PIXELS || frame.width>8192 || frame.height>8192 ||
           frame.rgb.size()!=pixels*3)throw Fault("invalid desktop RGB frame");
        if(stamp && (!stamp->sequence || !stamp->width || !stamp->height ||
           stamp->width>8192 || stamp->height>8192 ||
           std::uint64_t(stamp->width)*stamp->height>MAX_DISPLAY_PIXELS))
            throw Fault("invalid desktop completed-frame stamp");
        if(effect_settings.persistence && !stamp)
            throw Fault("desktop persistence requires an explicit completed-frame stamp");
        effect_has_timing=stamp!=nullptr;
        if(effect_settings.softness || effect_settings.persistence) {
            effect_source=frame;
            effect_stamp=stamp ? *stamp:PresentationStamp{.sequence=1,.width=frame.width,.height=frame.height,.cut=true};
            if(!stamp)effects.invalidate(); // Legacy softness is stateless, never a guessed clock.
            refresh_effects(true);
        } else {
            effects.invalidate();effect_source.reset();
            effect_stamp=stamp ? std::optional<PresentationStamp>(*stamp):std::nullopt;
            effect_stats(stamp);upload(frame);
        }
    }
    struct MenuOverlay { std::string title; std::vector<DesktopHost::MenuOverlayRow> rows; std::uint64_t refresh=0; };
    std::optional<MenuOverlay> menu_overlay;  // #172: the host's menu, drawn over the image
    std::string notice;std::uint64_t notice_until=0;  // #197: brief host note
    bool window_icon_set=false;  // #200
    void draw_notice() {
        int output_w=0,output_h=0;
        checked(SDL_GetRenderOutputSize(renderer,&output_w,&output_h),"query notice output size");
        checked(SDL_SetRenderLogicalPresentation(renderer,0,0,SDL_LOGICAL_PRESENTATION_DISABLED),"notice presentation");
        const int scale=std::max(1,std::min(output_w/320,output_h/240));
        const float cell=8.0f*scale;
        const SDL_FRect box{cell,cell,(static_cast<float>(notice.size())+2)*cell,2*cell};
        checked(SDL_SetRenderDrawBlendMode(renderer,SDL_BLENDMODE_BLEND),"notice blend");
        SDL_SetRenderDrawColor(renderer,0x0F,0x17,0x2A,220);SDL_RenderFillRect(renderer,&box);
        SDL_SetRenderDrawColor(renderer,0xFA,0xCC,0x15,255);SDL_RenderRect(renderer,&box);
        SDL_SetRenderScale(renderer,static_cast<float>(scale),static_cast<float>(scale));
        SDL_RenderDebugText(renderer,(box.x+cell)/scale,(box.y+cell/2)/scale,notice.c_str());
        SDL_SetRenderScale(renderer,1,1);
    }
    void draw_menu_overlay() {
        auto& p=*this;
        const auto& title=menu_overlay->title;const auto& rows=menu_overlay->rows;const auto refresh=menu_overlay->refresh;
    // Draw in output pixels: logical presentation off, integer text scale.
    int output_w=0,output_h=0;
    checked(SDL_GetRenderOutputSize(p.renderer,&output_w,&output_h),"query menu output size");
    checked(SDL_SetRenderLogicalPresentation(p.renderer,0,0,SDL_LOGICAL_PRESENTATION_DISABLED),"menu presentation");
    // Layout in 8 px text cells (scaled): 48 columns, rows of 1.5 cells.
    constexpr int columns=48;
    const int lines=static_cast<int>(rows.size())+8;
    const int scale=std::max(1,std::min(output_w/((columns+4)*8),output_h/((lines*3/2+4)*8)));
    const float cell=8.0f*scale,row=cell*1.5f;
    const float panel_w=(columns+4)*cell,panel_h=(lines*1.5f+2)*cell;
    const float x0=(output_w-panel_w)/2,y0=(output_h-panel_h)/2;
    checked(SDL_SetRenderDrawBlendMode(p.renderer,SDL_BLENDMODE_BLEND),"menu blend");
    const SDL_FRect scrim{0,0,static_cast<float>(output_w),static_cast<float>(output_h)};
    SDL_SetRenderDrawColor(p.renderer,0,0,0,140);SDL_RenderFillRect(p.renderer,&scrim);       // 55% black
    const SDL_FRect panel{x0,y0,panel_w,panel_h};
    SDL_SetRenderDrawColor(p.renderer,0x0F,0x17,0x2A,235);SDL_RenderFillRect(p.renderer,&panel);  // slate
    SDL_SetRenderDrawColor(p.renderer,0x94,0xA3,0xB8,255);SDL_RenderRect(p.renderer,&panel);
    const auto text=[&](float x,float y,std::uint8_t r,std::uint8_t g,std::uint8_t b,const std::string& s) {
        SDL_SetRenderScale(p.renderer,static_cast<float>(scale),static_cast<float>(scale));
        SDL_SetRenderDrawColor(p.renderer,r,g,b,255);
        SDL_RenderDebugText(p.renderer,x/scale,y/scale,s.c_str());
        SDL_SetRenderScale(p.renderer,1,1);
    };
    float y=y0+cell;
    text(x0+2*cell,y,255,255,255,title);y+=row*1.5f;
    std::string section;const std::string* help=nullptr;
    for(const auto& item:rows) {
        if(item.section!=section) {
            section=item.section;
            y+=row*0.25f;
            std::string upper=section;for(auto& c:upper)c=static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
            text(x0+2*cell,y,0x94,0xA3,0xB8,upper);y+=row;
        }
        if(item.selected) {
            const SDL_FRect bar{x0+cell,y-cell*0.25f,panel_w-2*cell,row};
            SDL_SetRenderDrawColor(p.renderer,0xDC,0x26,0x26,255);SDL_RenderFillRect(p.renderer,&bar);
            if(!item.help.empty())help=&item.help;
        }
        const bool blink=item.selected && (refresh/30)%2==0;
        text(x0+2*cell,y,255,255,255,(item.selected ? (blink ? "> ":"  "):"  ")+item.label);
        if(!item.action) {
            std::string value=item.selected ? "< "+item.value+" >":item.value;
            if(item.next_launch && item.changed)value+=" (next launch)";
            const float vx=x0+panel_w-2*cell-static_cast<float>(value.size())*cell;
            text(vx,y,255,255,255,value);
        }
        y+=row;
    }
    y+=row*0.5f;
    if(help)text(x0+2*cell,y,0x94,0xA3,0xB8,help->substr(0,columns));
    const char* prompt="Arrows: choose   Enter: select   Esc: back";
    switch(p.menu_input) {
    case DesktopMenuInput::keyboard:break;
    case DesktopMenuInput::xbox:case DesktopMenuInput::gamepad:prompt="D-pad: choose   A: select   B: back";break;
    case DesktopMenuInput::playstation:prompt="D-pad: choose   Cross: select   Circle: back";break;
    case DesktopMenuInput::nintendo:prompt="D-pad: choose   B: select   A: back";break;
    }
    text(x0+2*cell,y0+panel_h-cell*1.75f,0x94,0xA3,0xB8,prompt);
    }
    void draw() {
        // Resize/expose/readback never clocks an effect. A geometry change
        // rebuilds it from the retained source and resets temporal admission.
        refresh_effects();
        if(texture) {
            int output_width=0,output_height=0;
            checked(SDL_GetRenderOutputSize(renderer,&output_width,&output_height),"query desktop output size");
            int logical_width=static_cast<int>(width), logical_height=static_cast<int>(height);
            auto mode=SDL_LOGICAL_PRESENTATION_LETTERBOX;
            switch(display_mode) {
            case DisplayMode::integer:
                if(output_width>=logical_width && output_height>=logical_height)
                    mode=SDL_LOGICAL_PRESENTATION_INTEGER_SCALE;
                break;
            case DisplayMode::square:break;
            case DisplayMode::four_three:logical_width=4;logical_height=3;break;
            case DisplayMode::sixteen_nine:logical_width=16;logical_height=9;break;
            }
            checked(SDL_SetRenderLogicalPresentation(renderer,logical_width,logical_height,mode),
                    "set desktop letterbox");
        }
        checked(SDL_SetRenderDrawColor(renderer,0,0,0,255),"set clear color");
        checked(SDL_RenderClear(renderer),"clear desktop target");
        if(!texture)return;
#if SDL_VERSION_ATLEAST(3,4,0)
        if(shader_state)checked(SDL_SetGPURenderState(renderer,shader_state),"bind display shader");
#endif
        checked(SDL_RenderTexture(renderer,texture,nullptr,nullptr),"draw desktop frame");
#if SDL_VERSION_ATLEAST(3,4,0)
        if(shader_state)checked(SDL_SetGPURenderState(renderer,nullptr),"unbind display shader");
#endif
        if(menu_overlay)draw_menu_overlay();
        if(!notice.empty() && SDL_GetTicks()<notice_until)draw_notice();
    }
    void create_renderer(DisplayShader selected) {
        effect=selected;
        if(effect==DisplayShader::off) {
            renderer=SDL_CreateRenderer(window,nullptr);
            checked(renderer!=nullptr,"create desktop renderer");
            return;
        }
#if SDL_VERSION_ATLEAST(3,4,0)
        gpu=SDL_CreateGPUDevice(SDL_GPU_SHADERFORMAT_SPIRV|SDL_GPU_SHADERFORMAT_DXIL,false,nullptr);
        checked(gpu!=nullptr,"create display shader device");
        renderer=SDL_CreateGPURenderer(gpu,window);
        checked(renderer!=nullptr,"create display shader renderer");
        const bool spirv=(SDL_GetGPUShaderFormats(gpu)&SDL_GPU_SHADERFORMAT_SPIRV)!=0;
        SDL_GPUShaderCreateInfo description{};
        description.code=spirv ? display_shader::spirv:display_shader::dxil;
        description.code_size=spirv ? sizeof(display_shader::spirv):sizeof(display_shader::dxil);
        description.entrypoint="main";
        description.format=spirv ? SDL_GPU_SHADERFORMAT_SPIRV:SDL_GPU_SHADERFORMAT_DXIL;
        description.stage=SDL_GPU_SHADERSTAGE_FRAGMENT;
        description.num_samplers=1;
        description.num_uniform_buffers=1;
        shader=SDL_CreateGPUShader(gpu,&description);
        checked(shader!=nullptr,"create display shader");
        SDL_GPURenderStateCreateInfo state{};
        state.fragment_shader=shader;
        shader_state=SDL_CreateGPURenderState(renderer,&state);
        checked(shader_state!=nullptr,"create display shader state");
        update_shader_parameters();
        filter=SDL_SCALEMODE_LINEAR;
#else
        throw Fault("Display shaders require SDL 3.4 or newer");
#endif
    }
    void update_shader_parameters() {
#if SDL_VERSION_ATLEAST(3,4,0)
        if(!shader_state)return;
        const auto tint=ShaderParameters::temperature_tint(shader_parameters.temperature);
        const std::array<float,20> uniforms{
            (effect==DisplayShader::crt || effect==DisplayShader::crt_mask) ? 1.0f:0.0f,
            effect==DisplayShader::smooth ? 1.0f:0.0f,
            effect==DisplayShader::lcd ? 1.0f:0.0f,
            effect==DisplayShader::mono ? 1.0f:effect==DisplayShader::crt_mask ? 2.0f:0.0f,
            shader_parameters.scanline/100.0f,shader_parameters.mask/100.0f,
            shader_parameters.grid/100.0f,shader_parameters.vignette/100.0f,
            shader_parameters.brightness/100.0f,shader_parameters.saturation/100.0f,
            shader_parameters.dedither/100.0f,static_cast<float>(pixel_scale),
            shader_parameters.contrast/100.0f,100.0f/static_cast<float>(shader_parameters.gamma),0.0f,0.0f,
            tint[0],tint[1],tint[2],0.0f,
        };
        checked(SDL_SetGPURenderStateFragmentUniforms(shader_state,0,uniforms.data(),sizeof(uniforms)),
                "set display shader uniforms");
#endif
    }
    DesktopSettings settings() const {
        int width=0,height=0;checked(SDL_GetWindowSize(window,&width,&height),"query display window size");
        const bool full=(SDL_GetWindowFlags(window)&SDL_WINDOW_FULLSCREEN)!=0;
        if(full){width=static_cast<int>(windowed_extent.width);height=static_cast<int>(windowed_extent.height);}
        return {static_cast<unsigned>(width),static_cast<unsigned>(height),
            full,display_mode,
            filter==SDL_SCALEMODE_LINEAR ? DisplayFilter::linear:DisplayFilter::nearest};
    }
    // Previews describe a normal window: F11 from a maximized one restores it
    // first and maximizes it again when fullscreen ends.
    void leave_maximized() {
        if((SDL_GetWindowFlags(window)&(SDL_WINDOW_FULLSCREEN|SDL_WINDOW_MAXIMIZED))!=SDL_WINDOW_MAXIMIZED)return;
        checked(SDL_RestoreWindow(window),"restore maximized window");
        checked(SDL_SyncWindow(window),"synchronize restored window");
        maximize_again=true;
    }
    void apply_settings(const DesktopSettings& next) {
        const bool full=(SDL_GetWindowFlags(window)&SDL_WINDOW_FULLSCREEN)!=0;
        if(full!=next.fullscreen) {
            checked(SDL_SetWindowFullscreen(window,next.fullscreen),"request display fullscreen");
            checked(SDL_SyncWindow(window),"synchronize display fullscreen");
            if(((SDL_GetWindowFlags(window)&SDL_WINDOW_FULLSCREEN)!=0)!=next.fullscreen)
                throw Fault("window system refused fullscreen request");
        }
        if(!next.fullscreen) {
            if(SDL_GetWindowFlags(window)&SDL_WINDOW_MAXIMIZED) {
                checked(SDL_RestoreWindow(window),"restore maximized display window");
                checked(SDL_SyncWindow(window),"synchronize restored display window");
            }
            checked(SDL_SetWindowSize(window,static_cast<int>(next.width),static_cast<int>(next.height)),"request display size");
            checked(SDL_SyncWindow(window),"synchronize display size");
            int actual_width=0,actual_height=0;
            checked(SDL_GetWindowSize(window,&actual_width,&actual_height),"query applied display size");
            if(actual_width!=static_cast<int>(next.width) || actual_height!=static_cast<int>(next.height))
                throw Fault("window system refused display size request");
            if(maximize_again) {checked(SDL_MaximizeWindow(window),"maximize display window");SDL_SyncWindow(window);maximize_again=false;}
        }
        windowed_extent={next.width,next.height};
        display_mode=next.mode;
        filter=next.filter==DisplayFilter::linear ? SDL_SCALEMODE_LINEAR:SDL_SCALEMODE_NEAREST;
#if SDL_VERSION_ATLEAST(3,4,0)
        if(shader_state)filter=SDL_SCALEMODE_LINEAR;
#endif
        if(texture)checked(SDL_SetTextureScaleMode(texture,filter),"set display filter");
        effects.invalidate();refresh_effects(true);
        draw();checked(SDL_RenderPresent(renderer),"redraw display settings");
    }
    void commit_display() {
        checked(SDL_SetWindowTitle(window,(title+(paused ? " [Paused]":"")).c_str()),"restore display title");
        display_backup.reset();display_deadline=0;
    }
};

namespace {
// #200: a window icon from a .png (SDL 3.4+), .bmp or .ico file. An .ico holds
// several frames, each a PNG or a BMP DIB; the largest is used. Everything is
// bounds-checked and anything unexpected is refused rather than guessed.
SDL_Surface* load_window_icon(const std::string& path) {
    std::ifstream file(std::filesystem::path(std::u8string(reinterpret_cast<const char8_t*>(path.data()),path.size())),std::ios::binary);
    if(!file)throw Fault("window icon file cannot be opened");
    std::vector<std::uint8_t> data;
    char byte;
    while(data.size()<=4*1024*1024 && file.get(byte))data.push_back(static_cast<std::uint8_t>(byte));
    if(data.empty() || data.size()>4*1024*1024)throw Fault("window icon must be 1 byte to 4 MiB");
    const auto le16=[&](std::size_t at){return unsigned(data[at])|unsigned(data[at+1])<<8;};
    const auto le32=[&](std::size_t at){return std::uint32_t(le16(at))|std::uint32_t(le16(at+2))<<16;};
    const auto from_memory=[](const std::uint8_t* bytes,std::size_t size,bool png)->SDL_Surface* {
        SDL_IOStream* io=SDL_IOFromConstMem(bytes,size);
        if(!io)return nullptr;
#if SDL_VERSION_ATLEAST(3,4,0)
        if(png)return SDL_LoadPNG_IO(io,true);
#else
        if(png){SDL_CloseIO(io);throw Fault("PNG window icons require SDL 3.4 or newer");}
#endif
        return SDL_LoadBMP_IO(io,true);
    };
    static constexpr std::uint8_t png_magic[]={0x89,0x50,0x4E,0x47,0x0D,0x0A,0x1A,0x0A};
    const auto is_png=[&](std::size_t at,std::size_t size){
        return size>=8 && std::equal(std::begin(png_magic),std::end(png_magic),data.begin()+static_cast<std::ptrdiff_t>(at));
    };
    SDL_Surface* icon=nullptr;
    if(is_png(0,data.size()))icon=from_memory(data.data(),data.size(),true);
    else if(data.size()>=2 && data[0]=='B' && data[1]=='M')icon=from_memory(data.data(),data.size(),false);
    else if(data.size()>=6 && le16(0)==0 && le16(2)==1) {
        const unsigned count=le16(4);
        if(!count || 6+16*std::size_t(count)>data.size())throw Fault("window icon .ico directory is truncated");
        std::size_t best=count;std::uint64_t best_area=0;
        for(unsigned i=0;i<count;++i) {
            const std::size_t entry=6+16*std::size_t(i);
            const std::uint64_t w=data[entry] ? data[entry]:256,h=data[entry+1] ? data[entry+1]:256;
            const auto size=le32(entry+8),offset=le32(entry+12);
            if(!size || offset>data.size() || size>data.size()-offset)throw Fault("window icon .ico frame lies outside the file");
            if(w*h>best_area){best_area=w*h;best=i;}
        }
        const std::size_t entry=6+16*best;
        const std::size_t size=le32(entry+8),offset=le32(entry+12);
        if(is_png(offset,size))icon=from_memory(&data[offset],size,true);
        else {
            // A DIB: a BITMAPINFOHEADER whose height counts the colour image
            // and its AND mask. Give SDL a BMP file with the real height.
            if(size<40 || le32(offset)<40)throw Fault("window icon .ico frame is not a PNG or BMP image");
            std::vector<std::uint8_t> bmp(14+size);
            std::copy(data.begin()+static_cast<std::ptrdiff_t>(offset),data.begin()+static_cast<std::ptrdiff_t>(offset+size),bmp.begin()+14);
            const auto height=static_cast<std::int32_t>(le32(offset+8))/2;
            for(unsigned i=0;i<4;++i)bmp[14+8+i]=static_cast<std::uint8_t>(std::uint32_t(height)>>(8*i));
            const auto header=le32(offset),bits=le16(offset+14),colours=le32(offset+32);
            const std::uint32_t palette=bits<=8 ? (colours ? colours:(1U<<bits))*4:0;
            const std::uint32_t pixels=14+header+palette,total=static_cast<std::uint32_t>(bmp.size());
            bmp[0]='B';bmp[1]='M';
            for(unsigned i=0;i<4;++i){bmp[2+i]=static_cast<std::uint8_t>(total>>(8*i));bmp[10+i]=static_cast<std::uint8_t>(pixels>>(8*i));}
            icon=from_memory(bmp.data(),bmp.size(),false);
        }
    } else throw Fault("window icon must be a .png, .bmp or .ico file");
    if(!icon)throw Fault(std::string("window icon could not be decoded: ")+SDL_GetError());
    return icon;
}
} // namespace

DesktopHost::DesktopHost(const DesktopOptions& options):impl_(std::make_unique<Impl>()) {
    if(!options.shader_parameters.valid())throw Fault("shader percentage out of range");
    if(!options.effect_settings.valid())throw Fault("display effect percentage out of range");
    if(options.scale==0 || options.scale>6 || options.title.size()>256)
        throw Fault("desktop scale/title out of range");
    auto& p=*impl_;
    p.shader_parameters=options.shader_parameters;
    p.effect_settings=options.effect_settings;
    p.display_palette=options.display_palette;
    p.windowed_extent={256*options.scale,240*options.scale};
    p.input=options.input_profile.empty() ? default_desktop_input_profile():read_desktop_input_profile(options.input_profile);
    if(p.input.hotkeys.gamepad_index>=0) {
        for(unsigned slot=0;slot<p.input.slots.size();++slot)
            if(p.input.slots[slot].gamepad_index==p.input.hotkeys.gamepad_index)p.hotkey_slot=static_cast<int>(slot);
        if(p.hotkey_slot<0)throw Fault("desktop gamepad hotkeys require the gamepad of a player slot");
    }
    p.title=options.title;p.paced=options.paced;
    p.display_mode=options.display_mode;
    p.filter=options.display_filter==DisplayFilter::linear ? SDL_SCALEMODE_LINEAR:SDL_SCALEMODE_NEAREST;
    checked(SDL_InitSubSystem(SDL_INIT_VIDEO|SDL_INIT_GAMEPAD),"initialize SDL desktop");
    p.initialized=true;
    const SDL_WindowFlags flags=SDL_WINDOW_RESIZABLE|SDL_WINDOW_HIGH_PIXEL_DENSITY|
        (options.hidden ? SDL_WINDOW_HIDDEN:0)|(options.fullscreen ? SDL_WINDOW_FULLSCREEN:0);
    p.window=SDL_CreateWindow(p.title.c_str(),static_cast<int>(256*options.scale),static_cast<int>(240*options.scale),flags);
    checked(p.window!=nullptr,"create desktop window");
    if(!options.window_icon.empty()) {
        // A file that cannot be read or decoded is refused. A platform that
        // cannot show window icons (Wayland, SDL's dummy driver) just keeps
        // its default: the icon is cosmetic and never stops the game.
        SDL_Surface* icon=load_window_icon(options.window_icon);
        p.window_icon_set=SDL_SetWindowIcon(p.window,icon);
        SDL_DestroySurface(icon);
    }
    p.create_renderer(options.display_shader);
    // Guest rate is paced from its master clock, never the monitor refresh.
    // VSync (#154) only makes presents wait for a vblank; it never paces the guest.
    if(options.display_paced && !options.paced)throw Fault("display-paced presents require pacing (not --unthrottled on)");
    const bool vsync=options.vsync || options.display_paced;
    checked(SDL_SetRenderVSync(p.renderer,vsync ? 1:0),vsync ? "enable renderer vsync":"disable renderer vsync");
    if(const auto* mode=SDL_GetCurrentDisplayMode(SDL_GetDisplayForWindow(p.window)))
        p.refresh_hz=mode->refresh_rate_denominator ? double(mode->refresh_rate_numerator)/mode->refresh_rate_denominator:mode->refresh_rate;
    if(options.display_paced) {
        if(!(p.refresh_hz>=24 && p.refresh_hz<=1000))
            throw Fault("display-paced presents require a known display refresh rate of 24 to 1000 Hz");
        p.display_paced=true;
        // Present 2 ms before each predicted vblank; a VSync present then waits at most that long.
        p.present_clock.set_period(static_cast<std::uint64_t>(SECOND_NS/p.refresh_hz),2000000);
    }
    // A VSync present can end a little after a frame's deadline; catch that
    // up (up to two refreshes, or 2 frames at 60 Hz) instead of discarding it.
    if(vsync)p.pacer.set_late_tolerance(SECOND_NS/30);
    checked(SDL_SetWindowMinimumSize(p.window,128,120),"set minimum window size");
    p.focused=(SDL_GetWindowFlags(p.window)&SDL_WINDOW_INPUT_FOCUS)!=0;
    p.open_gamepad();
    // #207: keep pacing steady when the window loses focus or is covered.
    p.scheduling=detail::raise_host_scheduling();
    p.stats.power_throttling_opt_out=p.scheduling.power_throttling_opt_out;
    p.stats.mmcss_games=p.scheduling.mmcss_games;
}
DesktopHost::~DesktopHost()=default;
bool DesktopHost::poll() {
    auto& p=*impl_;++p.stats.polls;
    bool display_prompt_seen=p.display_backup.has_value();
    if(p.display_backup && SDL_GetTicks()>=p.display_deadline)cancel_display();
    SDL_Event event;
    while(SDL_PollEvent(&event)) {
        if(event.type==SDL_EVENT_QUIT)p.quit=true;
        else if(event.type==SDL_EVENT_GAMEPAD_ADDED || event.type==SDL_EVENT_GAMEPAD_REMOVED)p.open_gamepad();
        else if(event.type==SDL_EVENT_GAMEPAD_BUTTON_DOWN || event.type==SDL_EVENT_GAMEPAD_BUTTON_UP) {
            for(unsigned slot=0;slot<p.gamepads.size();++slot) {
                if(!p.gamepads[slot] || event.gbutton.which!=SDL_GetGamepadID(p.gamepads[slot]))continue;
                ++p.stats.gamepad_events;
                if(p.menu_mode) {
                    if(event.type!=SDL_EVENT_GAMEPAD_BUTTON_DOWN || !p.focused)continue;
                    p.note_pad(p.gamepads[slot]);
                    // The menu combination itself is a hotkey (handled by the combo poll).
                    if(static_cast<int>(slot)==p.hotkey_slot && (static_cast<int>(event.gbutton.button)==p.input.hotkeys.modifier ||
                       (event.gbutton.button<p.input.hotkeys.gamepad.size() && p.input.hotkeys.gamepad[event.gbutton.button]!=DesktopHotkey::none)))continue;
                    switch(event.gbutton.button) {
                    case SDL_GAMEPAD_BUTTON_DPAD_UP:p.menu_keys.push_back(DesktopMenuKey::up);break;
                    case SDL_GAMEPAD_BUTTON_DPAD_DOWN:p.menu_keys.push_back(DesktopMenuKey::down);break;
                    case SDL_GAMEPAD_BUTTON_DPAD_LEFT:p.menu_keys.push_back(DesktopMenuKey::left);break;
                    case SDL_GAMEPAD_BUTTON_DPAD_RIGHT:p.menu_keys.push_back(DesktopMenuKey::right);break;
                    case SDL_GAMEPAD_BUTTON_SOUTH:p.menu_keys.push_back(DesktopMenuKey::confirm);break;
                    case SDL_GAMEPAD_BUTTON_EAST:case SDL_GAMEPAD_BUTTON_START:p.menu_keys.push_back(DesktopMenuKey::back);break;
                    default:break;
                    }
                    continue;
                }
                if(event.type==SDL_EVENT_GAMEPAD_BUTTON_DOWN && p.focused && !p.paused &&
                   event.gbutton.button<SDL_GAMEPAD_BUTTON_COUNT && !p.withheld_at_press(slot,event.gbutton.button))
                    p.pulse(p.gamepad_pending[slot],p.input.slots[slot].gamepad_buttons[event.gbutton.button]);
            }
        }
        else if(event.type==SDL_EVENT_WINDOW_CLOSE_REQUESTED && event.window.windowID==window_id())p.quit=true;
        else if(event.type==SDL_EVENT_WINDOW_FOCUS_LOST && event.window.windowID==window_id()) {
            if(p.display_backup)cancel_display();
            p.focused=false;p.keys.fill(false);p.pressed.fill(0);p.clear_pending();++p.stats.focus_losses;
            p.ff_key=false;p.ff_pad=false;
        } else if(event.type==SDL_EVENT_WINDOW_FOCUS_GAINED && event.window.windowID==window_id())p.focused=true;
        else if((event.type==SDL_EVENT_WINDOW_PIXEL_SIZE_CHANGED || event.type==SDL_EVENT_WINDOW_EXPOSED) && event.window.windowID==window_id()) {
            if(event.type==SDL_EVENT_WINDOW_PIXEL_SIZE_CHANGED)++p.stats.resize_events;
            // Redraw the retained texture even when guest execution is paused.
            p.draw();checked(SDL_RenderPresent(p.renderer),"refresh desktop window");
        }
        else if((event.type==SDL_EVENT_KEY_DOWN || event.type==SDL_EVENT_KEY_UP) && event.key.windowID==window_id() && p.focused) {
            const auto code=event.key.scancode;
            if(code>=0 && code<SDL_SCANCODE_COUNT && p.confirmation_keys[code]) {
                if(event.type==SDL_EVENT_KEY_UP)p.confirmation_keys[code]=false;
                continue;
            }
            if((p.display_backup || display_prompt_seen) && (event.key.scancode==SDL_SCANCODE_RETURN || event.key.scancode==SDL_SCANCODE_ESCAPE)) {
                if(event.type==SDL_EVENT_KEY_DOWN && !event.key.repeat) {
                    p.confirmation_keys[event.key.scancode]=true;
                    if(p.display_backup) {
                        if(event.key.scancode==SDL_SCANCODE_RETURN && SDL_GetTicks()<p.display_deadline)p.commit_display();
                        else cancel_display();
                    }
                    reset_input();
                }
                continue;
            }
            ++p.stats.keyboard_events;
            const auto key=event.key.scancode;
            if(key>=0 && key<SDL_SCANCODE_COUNT && p.input.hotkeys.keyboard[key]!=DesktopHotkey::none) {
                // Hotkey keys are reserved from guest bindings by the profile.
                const auto action=p.input.hotkeys.keyboard[key];
                if(action==DesktopHotkey::menu && event.key.down)p.menu_input=DesktopMenuInput::keyboard;
                if(action==DesktopHotkey::fast_forward)p.ff_key=event.key.down;
                else if(event.key.down && !event.key.repeat)p.hotkey_events.push_back(action);
                continue;
            }
            if(p.menu_mode) {
                if(!event.key.down)continue;
                p.menu_input=DesktopMenuInput::keyboard;
                switch(key) {
                case SDL_SCANCODE_UP:p.menu_keys.push_back(DesktopMenuKey::up);break;
                case SDL_SCANCODE_DOWN:p.menu_keys.push_back(DesktopMenuKey::down);break;
                case SDL_SCANCODE_LEFT:p.menu_keys.push_back(DesktopMenuKey::left);break;
                case SDL_SCANCODE_RIGHT:p.menu_keys.push_back(DesktopMenuKey::right);break;
                case SDL_SCANCODE_RETURN:case SDL_SCANCODE_KP_ENTER:case SDL_SCANCODE_SPACE:
                    if(!event.key.repeat)p.menu_keys.push_back(DesktopMenuKey::confirm);
                    break;
                case SDL_SCANCODE_ESCAPE:case SDL_SCANCODE_BACKSPACE:
                    if(!event.key.repeat)p.menu_keys.push_back(DesktopMenuKey::back);
                    break;
                default:break;
                }
                continue;
            }
            if(key>=0 && key<SDL_SCANCODE_COUNT)p.keys[static_cast<unsigned>(key)]=event.key.down;
            if(event.key.down && !event.key.repeat) {
                std::uint16_t mask=0;
                for(unsigned slot=0;slot<p.input.slots.size();++slot) {
                    const auto selected=p.key_mask(slot,key);mask|=selected;
                    if(!p.paused)p.pulse(p.keyboard_pending[slot],selected);
                }
                if(!mask && key!=SDL_SCANCODE_ESCAPE && key!=SDL_SCANCODE_SPACE && key!=SDL_SCANCODE_F11) {
                    ++p.stats.unmapped_key_down;
                    p.stats.last_unmapped_scancode=static_cast<std::uint32_t>(key);
                }
                if(key==SDL_SCANCODE_ESCAPE)p.quit=true;
                else if(key==SDL_SCANCODE_SPACE) {
                    p.paused=!p.paused;p.pacer.reset();p.clear_pending();
                    checked(SDL_SetWindowTitle(p.window,(p.title+(p.paused ? " [Paused]":"")).c_str()),"update pause title");
                } else if(key==SDL_SCANCODE_F11) {
                    // A refused change is shown to the player. It must not end the
                    // session, which would lose this session's backup memory.
                    try {
                        if(p.display_backup)cancel_display();
                        else {
                            p.leave_maximized();
                            auto next=display_settings();next.fullscreen=!next.fullscreen;preview_display(next);display_prompt_seen=true;
                        }
                    } catch(const Fault&) {show_notice("DISPLAY CHANGE REFUSED");}
                }
            }
        }
    }
    p.poll_hotkey_pad();
    p.pressed.fill(0);
    if(p.focused && !p.paused && !p.menu_mode) {
        for(unsigned slot=0;slot<p.input.slots.size();++slot) {
            for(unsigned n=0;n<p.keys.size();++n)if(p.keys[n])p.pressed[slot]|=p.key_mask(slot,static_cast<SDL_Scancode>(n));
            p.pressed[slot]|=p.gamepad_mask(slot);
        }
    }
    if(p.paused)SDL_Delay(5);
    return !p.quit;
}
bool DesktopHost::paused() const{return impl_->paused;}
bool DesktopHost::fast_forward_held() const{return impl_->focused && (impl_->ff_key || impl_->ff_pad);}
void DesktopHost::set_speed(unsigned speed) {impl_->pacer.set_speed(speed);}
const DesktopHotkeys& DesktopHost::hotkeys() const {return impl_->input.hotkeys;}
void DesktopHost::save_screenshot(const std::string& new_path) {
    const auto path=std::filesystem::path(std::u8string(reinterpret_cast<const char8_t*>(new_path.c_str())));
    if(std::filesystem::exists(path))throw Fault("screenshot output exists");
    auto frame=readback();
    auto* surface=SDL_CreateSurfaceFrom(static_cast<int>(frame.width),static_cast<int>(frame.height),
        SDL_PIXELFORMAT_RGB24,frame.rgb.data(),static_cast<int>(frame.width*3));
    checked(surface!=nullptr,"wrap screenshot pixels");
    const bool saved=SDL_SavePNG(surface,new_path.c_str());
    SDL_DestroySurface(surface);
    checked(saved,"write screenshot PNG");
}
std::vector<DesktopHotkey> DesktopHost::take_hotkeys() {
    std::vector<DesktopHotkey> events;events.swap(impl_->hotkey_events);return events;
}
void DesktopHost::block_held_input() {
    auto& p=*impl_;p.keys.fill(false);p.pressed.fill(0);p.clear_pending();
    for(unsigned slot=0;slot<p.gamepads.size();++slot) {
        auto* pad=p.gamepads[slot];p.blocked_buttons[slot]=0;
        if(!pad)continue;
        for(unsigned n=0;n<32;++n)if(SDL_GetGamepadButton(pad,static_cast<SDL_GamepadButton>(n)))p.blocked_buttons[slot]|=1u<<n;
    }
}
void DesktopHost::set_menu_mode(bool on) {
    auto& p=*impl_;
    if(on==p.menu_mode)return;
    p.menu_mode=on;p.menu_keys.clear();p.ff_key=false;p.ff_pad=false;p.menu_overlay.reset();
    p.keys.fill(false);p.pressed.fill(0);p.clear_pending();
    if(!on)block_held_input();
}
bool DesktopHost::menu_mode() const {return impl_->menu_mode;}
DesktopMenuInput DesktopHost::menu_input() const {return impl_->menu_input;}
std::vector<DesktopMenuKey> DesktopHost::take_menu_keys() {
    std::vector<DesktopMenuKey> keys;keys.swap(impl_->menu_keys);return keys;
}
void DesktopHost::present_menu_image(const VideoFrame& image) {
    auto& p=*impl_;
    p.menu_overlay.reset();
    p.image(image,nullptr);p.draw();
    checked(SDL_RenderPresent(p.renderer),"present menu");
}
bool DesktopHost::window_icon_set() const {return impl_->window_icon_set;}
void DesktopHost::show_notice(const std::string& text,unsigned milliseconds) {
    if(text.size()>48 || milliseconds>10000)throw Fault("desktop notice text or duration out of range");
    impl_->notice=text;impl_->notice_until=SDL_GetTicks()+milliseconds;
}
void DesktopHost::present_menu_overlay(const VideoFrame& background,const std::string& title,
                                       const std::vector<MenuOverlayRow>& rows,std::uint64_t refresh) {
    auto& p=*impl_;
    // Part of every draw while set, so resizes, exposes and captures keep it.
    p.menu_overlay=Impl::MenuOverlay{title,rows,refresh};
    p.image(background,nullptr);p.draw();
    checked(SDL_RenderPresent(p.renderer),"present menu overlay");
}
void DesktopHost::set_fullscreen(bool on) {
    auto& p=*impl_;
    checked(SDL_SetWindowFullscreen(p.window,on),"set fullscreen");
    SDL_SyncWindow(p.window);
}
std::uint16_t DesktopHost::buttons(unsigned slot) const {
    const auto& p=*impl_;
    if(slot>=p.input.slots.size())throw Fault("desktop input slot out of range");
    return p.focused && !p.paused ? p.pressed[slot]|p.pulse_mask(slot):0;
}
void DesktopHost::reset_input() {
    auto& p=*impl_;p.keys.fill(false);p.pressed.fill(0);p.clear_pending();
}
bool DesktopHost::checkpoint_input_quiescent() const {
    const auto& p=*impl_;
    for(unsigned slot=0;slot<p.input.slots.size();++slot) {
        if(p.pulse_mask(slot) || p.gamepad_mask(slot))return false;
        for(unsigned n=0;n<p.keys.size();++n)if(p.keys[n] && p.key_mask(slot,static_cast<SDL_Scancode>(n)))return false;
    }
    return true;
}
void DesktopHost::present(const VideoFrame& frame) {
    redraw(frame);
    ++impl_->stats.presented;
    impl_->completed_frame();
}
void DesktopHost::present(const VideoFrame& frame,const PresentationStamp& stamp) {
    redraw(frame,stamp);
    ++impl_->stats.presented;
    impl_->completed_frame();
}
void DesktopHost::guest_frame_completed() {
    ++impl_->stats.presented;
    impl_->completed_frame();
}
void DesktopHost::redraw(const VideoFrame& frame) {
    auto& p=*impl_;
    p.image(frame,nullptr);
    p.draw();checked(SDL_RenderPresent(p.renderer),"present desktop frame");
}
void DesktopHost::redraw(const VideoFrame& frame,const PresentationStamp& stamp) {
    auto& p=*impl_;
    p.image(frame,&stamp);
    p.draw();checked(SDL_RenderPresent(p.renderer),"present desktop frame");
}
DesktopExtent DesktopHost::drawable_size() const {
    int width=0,height=0;
    checked(SDL_GetRenderOutputSize(impl_->renderer,&width,&height),"query desktop drawable size");
    return {static_cast<unsigned>(std::max(width,0)),static_cast<unsigned>(std::max(height,0))};
}
void DesktopHost::resize_window(unsigned width,unsigned height) {
    if(impl_->display_backup)throw Fault("confirm or cancel the pending display change before resizing");
    if(width<128 || height<120 || width>4096 || height>4096)
        throw Fault("desktop window size must be within 128x120 and 4096x4096");
    auto* window=impl_->window;
    if(SDL_GetWindowFlags(window)&(SDL_WINDOW_FULLSCREEN|SDL_WINDOW_MAXIMIZED))
        throw Fault("window resize requires a non-maximized window");
    checked(SDL_SetWindowSize(window,static_cast<int>(width),static_cast<int>(height)),"request desktop window size");
    checked(SDL_SyncWindow(window),"synchronize desktop window size");
}
DesktopSettings DesktopHost::display_settings() const {return impl_->settings();}
bool DesktopHost::display_change_pending() const {return impl_->display_backup.has_value();}
void DesktopHost::preview_display(const DesktopSettings& next,unsigned timeout_ms) {
    auto& p=*impl_;
    if(p.display_backup)throw Fault("a display confirmation is already pending");
    if(next.width<128 || next.height<120 || next.width>4096 || next.height>4096 ||
       !timeout_ms || timeout_ms>30000 ||
       (next.mode!=DisplayMode::integer && next.mode!=DisplayMode::square && next.mode!=DisplayMode::four_three && next.mode!=DisplayMode::sixteen_nine) ||
       (next.filter!=DisplayFilter::nearest && next.filter!=DisplayFilter::linear))
        throw Fault("invalid display settings preview");
    if(SDL_GetWindowFlags(p.window)&SDL_WINDOW_MAXIMIZED)throw Fault("display preview requires a non-maximized window");
    p.display_backup=p.settings();
    // Confirmation keys cannot retain a guest Run binding during the prompt.
    if(p.keys[SDL_SCANCODE_RETURN])p.confirmation_keys[SDL_SCANCODE_RETURN]=true;
    p.keys[SDL_SCANCODE_RETURN]=false;
    for(unsigned slot=0;slot<5;++slot) {
        const auto mask=p.key_mask(slot,SDL_SCANCODE_RETURN);
        p.pressed[slot]&=static_cast<std::uint16_t>(~mask);
        for(unsigned n=0;n<12;++n)if(mask&(1u<<n))p.keyboard_pending[slot][n]=0;
    }
    p.display_deadline=SDL_GetTicks()+timeout_ms;
    try {
        p.apply_settings(next);
        checked(SDL_SetWindowTitle(p.window,(p.title+" [Keep display? Enter confirms, Esc reverts]").c_str()),"set display confirmation title");
    } catch(...) {
        cancel_display();throw;
    }
}
void DesktopHost::confirm_display() {
    auto& p=*impl_;
    if(!p.display_backup)throw Fault("no display confirmation is pending");
    // A caller cannot confirm an expired preview between event polls.
    if(SDL_GetTicks()>=p.display_deadline) {cancel_display();throw Fault("display confirmation expired");}
    p.commit_display();
}
void DesktopHost::cancel_display() {
    auto& p=*impl_;
    if(!p.display_backup)throw Fault("no display confirmation is pending");
    p.apply_settings(*p.display_backup);
    p.display_backup.reset();p.display_deadline=0;
    checked(SDL_SetWindowTitle(p.window,(p.title+(p.paused ? " [Paused]":"")).c_str()),"restore display title");
}
std::string DesktopHost::renderer_backend() const {
#if SDL_VERSION_ATLEAST(3,4,0)
    if(impl_->gpu)return SDL_GetGPUDeviceDriver(impl_->gpu);
#endif
    const auto* name=SDL_GetRendererName(impl_->renderer);
    return name ? name:"";
}
void DesktopHost::set_shader_parameters(const ShaderParameters& parameters) {
    if(!parameters.valid())throw Fault("shader percentage out of range");
    auto& p=*impl_;const auto previous=p.shader_parameters;
    p.shader_parameters=parameters;
    try{p.update_shader_parameters();}
    catch(...){p.shader_parameters=previous;throw;}
}
void DesktopHost::set_effect_settings(const PresentationEffectSettings& settings) {
    if(!settings.valid())throw Fault("display effect percentage out of range");
    auto& p=*impl_;
    if(settings==p.effect_settings)return;
    if(settings.persistence && p.effect_source && !p.effect_has_timing)
        throw Fault("desktop persistence requires an explicit completed-frame stamp");
    p.effect_settings=settings;p.effects.invalidate();
    if(p.effect_source) {
        if(!settings.softness && !settings.persistence) {
            p.upload(*p.effect_source);p.effect_source.reset();p.effect_stamp.reset();
            p.stats.effect_temporal=false;p.stats.effect_reason=PresentationBreak::reset;
        } else p.refresh_effects(true);
        p.draw();checked(SDL_RenderPresent(p.renderer),"refresh display effects");
    }
}
PresentationEffectSettings DesktopHost::effect_settings() const {return impl_->effect_settings;}
void DesktopHost::reset_pacing() {impl_->pacer.reset();impl_->present_clock.reset();impl_->refresh_since_ns=0;}
bool DesktopHost::display_paced() const {return impl_->display_paced;}
double DesktopHost::display_refresh_hz() const {return impl_->refresh_hz;}
bool DesktopHost::display_present_due(std::uint64_t guest_ticks) {
    auto& p=*impl_;
    if(!p.display_paced || p.paused)return false;
    const auto now=SDL_GetTicksNS();
    return p.present_clock.due(now) && p.afford_present(now,guest_ticks);
}
bool DesktopHost::display_between_affordable() {
    auto& p=*impl_;
    if(!p.display_paced)return false;
    if(p.fits(SDL_GetTicksNS(),p.afford_ticks,p.budget.between_ns()))return true;
    // Shown plainly instead; the estimate shrinks so it is measured again (#165).
    p.budget.decline_between();++p.stats.display_between_declined;
    return false;
}
std::optional<std::uint64_t> DesktopHost::display_guest_ticks() const {
    const auto& p=*impl_;
    if(!p.display_paced)return std::nullopt;
    return p.pacer.guest_ticks_at(p.present_clock.next_vblank(SDL_GetTicksNS()));
}
void DesktopHost::present_display(const VideoFrame* frame,const PresentationStamp* stamp,DisplayPresent kind,std::uint64_t render_ns) {
    auto& p=*impl_;
    if(!p.display_paced)throw Fault("display present without display pacing");
    if(render_ns) {
        // Running average (1/8 weight) plus a quarter for variation.
        p.budget.between_sample(render_ns,p.present_clock.period_ns());
        const auto average=p.budget.between_average_ns();
        p.present_clock.set_lead(average+average/4);
        p.stats.display_lead_ns=p.present_clock.lead_ns();
    }
    const auto start=SDL_GetTicksNS();
    if(frame) {
        if(stamp)p.image(*frame,stamp);else p.image(*frame,nullptr);
    } else if(kind!=DisplayPresent::repeated)throw Fault("a new display present requires an image");
    p.draw();
    const auto before=SDL_GetTicksNS();
    checked(SDL_RenderPresent(p.renderer),"present display refresh");
    const auto after=SDL_GetTicksNS();
    p.stats.display_upload_ns+=before-start;p.stats.display_present_ns+=after-before;
    // Plain cost of a present: drawing, uploading and the call. The
    // in-between renderer's time (render_ns) is priced separately (#207).
    p.budget.plain_sample(after-start,p.present_clock.period_ns());
    p.stats.display_cost_ns=p.budget.plain_ns();
    // A refresh held back earlier but presented after all is not deferred.
    // (A hold-back just before a vblank and the present just after it serve
    // the same refresh, so either vblank matches.)
    const auto shown=p.present_clock.next_vblank(before),period=p.present_clock.period_ns();
    if(p.deferred_vblank && (p.deferred_vblank==shown || p.deferred_vblank+period==shown) && p.stats.display_deferred) {
        --p.stats.display_deferred;p.deferred_vblank=0;
    }
    p.present_clock.presented(before,after);
    p.refresh_handled(after);
    p.stats.display_present_max_ns=std::max(p.stats.display_present_max_ns,after-before);
    ++p.stats.display_presents;
    ++(kind==DisplayPresent::interpolated ? p.stats.display_interpolated:
       kind==DisplayPresent::latest ? p.stats.display_latest:p.stats.display_repeated);
}
void DesktopHost::skip_display_refresh() {
    auto& p=*impl_;
    if(!p.display_paced)throw Fault("display refresh skip without display pacing");
    const auto now=SDL_GetTicksNS();
    p.present_clock.skip(now);
    ++p.stats.display_repeated;
    p.refresh_handled(now);
}
void DesktopHost::pace(std::uint64_t ticks,const std::function<void()>& display_present) {
    auto& p=*impl_;
    if(!p.paced)return;
    const auto decision=p.pacer.plan(ticks,SDL_GetTicksNS(),p.paused);
    p.stats.pacing_last_lateness_ns=decision.lateness_ns;
    p.stats.pacing_max_lateness_ns=std::max(p.stats.pacing_max_lateness_ns,decision.lateness_ns);
    if(decision.reset==PaceReset::late) {
        ++p.stats.pacing_late_rebases;
        // Retain the old counter's >250ms late-reset meaning. The new counter
        // separately exposes all discarded host catch-up debt, even 1ns.
        if(decision.lateness_ns>SECOND_NS/4)++p.stats.pacing_resets;
    } else if(decision.reset==PaceReset::guest_jump || decision.reset==PaceReset::target_overflow) {
        ++p.stats.pacing_resets;
    } else if(decision.reset==PaceReset::guest_backwards || decision.reset==PaceReset::wall_backwards) {
        ++p.stats.pacing_discontinuities;
    }
    if(!p.display_paced || !display_present) {
        if(decision.wait_ns)SDL_DelayNS(decision.wait_ns);
        return;
    }
    // Display-paced (#154): wait for the guest deadline, presenting on each
    // refresh meanwhile, but only presents the guest can afford (#162): when
    // the time left before the deadline is less than a present's running
    // cost, the refresh is skipped and the guest keeps its clock.
    const auto deadline=SDL_GetTicksNS()+decision.wait_ns;
    for(;;) {
        const auto now=SDL_GetTicksNS();
        if(!p.paused && p.present_clock.due(now)) {
            if(!p.afford_present(now,ticks)) {
                if(now<deadline)SDL_DelayNS(deadline-now);
                break;
            }
            const auto presents=p.stats.display_presents,repeats=p.stats.display_repeated;
            display_present();
            if(p.stats.display_presents==presents && p.stats.display_repeated==repeats)
                throw Fault("display present callback neither presented nor skipped");
            continue;
        }
        if(now>=deadline)break;
        SDL_DelayNS(std::min(deadline-now,p.paused ? deadline-now:p.present_clock.until_due(now)));
    }
}
VideoFrame DesktopHost::readback() {
    auto& p=*impl_;
    int width=0,height=0;
    checked(SDL_GetRenderOutputSize(p.renderer,&width,&height),"query desktop output size");
    if(width<=0 || height<=0 || static_cast<std::uint64_t>(width)*height>MAX_CAPTURE_PIXELS)
        throw Fault("desktop capture exceeds four-million-pixel limit");
    // A hidden GPU swapchain can retain its old backbuffer extent after
    // resize. Compose into a target that matches the current drawable.
    using Texture=std::unique_ptr<SDL_Texture,decltype(&SDL_DestroyTexture)>;
    Texture capture(SDL_CreateTexture(p.renderer,SDL_PIXELFORMAT_RGBA32,
                                     SDL_TEXTUREACCESS_TARGET,width,height),SDL_DestroyTexture);
#if SDL_VERSION_ATLEAST(3,4,0)
    if(p.gpu)checked(capture!=nullptr,"create desktop GPU capture target");
#endif
    if(capture)checked(SDL_SetRenderTarget(p.renderer,capture.get()),"bind desktop capture target");
    using Surface=std::unique_ptr<SDL_Surface,decltype(&SDL_DestroySurface)>;
    Surface raw(nullptr,SDL_DestroySurface);
    try {
        p.draw();
        // Include the complete viewport and any letterbox bars.
        checked(SDL_SetRenderLogicalPresentation(p.renderer,0,0,SDL_LOGICAL_PRESENTATION_DISABLED),
                "select full desktop capture viewport");
        raw.reset(SDL_RenderReadPixels(p.renderer,nullptr));
        checked(raw!=nullptr,"read desktop target");
    } catch(...) {
        if(capture)SDL_SetRenderTarget(p.renderer,nullptr);
        throw;
    }
    if(capture)checked(SDL_SetRenderTarget(p.renderer,nullptr),"restore desktop window target");
    else checked(SDL_RenderPresent(p.renderer),"present captured desktop frame");
    Surface rgb(SDL_ConvertSurface(raw.get(),SDL_PIXELFORMAT_RGB24),SDL_DestroySurface);
    checked(rgb!=nullptr,"convert desktop capture");
    if(rgb->w<=0 || rgb->h<=0 || static_cast<std::uint64_t>(rgb->w)*rgb->h>MAX_CAPTURE_PIXELS)
        throw Fault("invalid desktop readback dimensions");
    VideoFrame result{static_cast<unsigned>(rgb->w),static_cast<unsigned>(rgb->h),{}};
    result.rgb.resize(static_cast<std::size_t>(result.width)*result.height*3);
    checked(SDL_LockSurface(rgb.get()),"lock desktop capture");
    for(unsigned y=0;y<result.height;++y)
        std::copy_n(static_cast<const std::uint8_t*>(rgb->pixels)+static_cast<std::size_t>(y)*rgb->pitch,
                    result.width*3,result.rgb.data()+static_cast<std::size_t>(y)*result.width*3);
    SDL_UnlockSurface(rgb.get());
    return result;
}
void DesktopHost::capture(const std::string& path) {
    const auto frame=readback();
    const auto file_path=std::filesystem::path(std::u8string(reinterpret_cast<const char8_t*>(path.c_str())));
    // C11 exclusive creation rejects an existing file, including a race after
    // CLI validation. No supplied input or previous capture is overwritten.
#ifdef _WIN32
    auto* file=_wfopen(file_path.c_str(),L"wbx");
#else
    auto* file=std::fopen(file_path.c_str(),"wbx");
#endif
    if(!file)throw Fault("cannot create new desktop capture");
    const auto written=std::fprintf(file,"P6\n%u %u\n255\n",frame.width,frame.height);
    const bool good=written>0 && std::fwrite(frame.rgb.data(),1,frame.rgb.size(),file)==frame.rgb.size();
    const bool closed=std::fclose(file)==0;
    if(!good || !closed)throw Fault("cannot write desktop capture");
}
std::uint32_t DesktopHost::window_id() const{return SDL_GetWindowID(impl_->window);}
const DesktopStats& DesktopHost::stats() const{return impl_->stats;}
} // namespace pce
