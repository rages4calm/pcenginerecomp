#pragma once
// In-game settings menu (#172). The host owns the menu's mechanics: opening,
// pausing, navigation, applying and persisting values. A port may draw it in
// its own style through RegisterDesktopMenu; otherwise the host draws a plain
// overlay. Host-only: nothing here touches guest state, checkpoints or identity.
#include "pce/runtime.hpp"
#include "pce/video.hpp"
#include "pce/desktop.hpp"
#include "pce/desktop_view.hpp"
#include <algorithm>
#include <charconv>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace pce {

struct DesktopMenuItem {
    enum class Kind : std::uint8_t {setting, action};
    Kind kind=Kind::setting;
    std::string id;        // Setting name ("hd", "host.port_view", ...) or action ("resume", "quit", ...)
    std::string section, label, help;
    std::vector<std::string> choices;  // One label per reachable value (min, min+step, ... max); empty: the number
    std::int64_t min=0, max=0, value=0, step=1;
    std::int64_t opened=0;  // Value when the menu was opened (changed_since_open)
    bool next_launch=false; // Saved for the next launch; does not change this session
    bool changed_since_open=false;
    std::string value_text() const {
        if(kind==Kind::action)return {};
        const auto index=(value-min)/step;
        if(index>=0 && static_cast<std::size_t>(index)<choices.size())return choices[static_cast<std::size_t>(index)];
        return std::to_string(value);
    }
};

// Everything a port needs to draw the menu. Valid during the draw call.
struct DesktopMenuView {
    const VideoFrame& background;          // The last presented image (the paused game)
    DesktopExtent drawable;                // Display pixels, for choosing a crisp text scale
    std::uint64_t refresh=0;               // Increments on every menu redraw (cursor blink)
    std::string_view title;
    const std::vector<DesktopMenuItem>& items;
    std::size_t selected=0;
    DesktopMenuInput input=DesktopMenuInput::keyboard;  // For button prompts (#174)
};

// Optional port drawing: draw the whole menu image into `output` and return
// true, or return false to use the host's overlay. Register once:
//     static pce::RegisterDesktopMenu menu(&draw_menu);
using DesktopMenuRenderer=bool(*)(const DesktopMenuView& view, VideoFrame& output);
inline DesktopMenuRenderer& desktop_menu_renderer() {
    static DesktopMenuRenderer renderer=nullptr;
    return renderer;
}
struct RegisterDesktopMenu {
    explicit RegisterDesktopMenu(DesktopMenuRenderer renderer) {desktop_menu_renderer()=renderer;}
};

// Navigation and values; no I/O. Selection skips nothing: every item is live.
class DesktopMenu {
public:
    std::vector<DesktopMenuItem> items;
    std::size_t selected=0;
    bool open=false;
    struct Change { std::size_t item; std::int64_t value; };

    void show() {
        open=true;selected=std::min(selected,items.empty() ? 0:items.size()-1);
        for(auto& item:items){item.opened=item.value;item.changed_since_open=false;}
    }
    // Returns the setting changed, or the action chosen ("resume", "quit", ...).
    struct Result { std::optional<Change> change; std::string action; bool close=false; };
    Result press(DesktopMenuKey key) {
        Result result;
        if(!open || items.empty()) {if(key==DesktopMenuKey::back)result.close=true;return result;}
        auto& item=items[selected];
        switch(key) {
        case DesktopMenuKey::up:selected=selected ? selected-1:items.size()-1;break;
        case DesktopMenuKey::down:selected=selected+1<items.size() ? selected+1:0;break;
        case DesktopMenuKey::back:result.close=true;break;
        case DesktopMenuKey::left:case DesktopMenuKey::right:case DesktopMenuKey::confirm: {
            if(item.kind==DesktopMenuItem::Kind::action) {
                if(key==DesktopMenuKey::confirm)result.action=item.id;
                break;
            }
            // Confirm cycles forward (wrapping), left/right step and stop at the ends.
            auto value=item.value;
            if(key==DesktopMenuKey::left)value=value-item.step<item.min ? item.min:value-item.step;
            else if(key==DesktopMenuKey::right)value=value>item.max-item.step ? item.max:value+item.step;
            else value=value>item.max-item.step ? item.min:value+item.step;
            if(value!=item.value) {
                item.value=value;item.changed_since_open=item.value!=item.opened;
                result.change=Change{selected,value};
            }
            break;
        }
        }
        return result;
    }
    DesktopMenuItem* find(std::string_view id) {
        for(auto& item:items)if(item.id==id)return &item;
        return nullptr;
    }
};

// --port-menu: the launcher's declaration of the port's settings for the
// menu. Items are separated by ';' and fields by '|', each field
// percent-encoded: name|section|label|choice,choice,...|help|live or next|min|max|step.
inline std::string desktop_menu_decode(std::string_view text) {
    std::string out;
    for(std::size_t i=0;i<text.size();++i) {
        if(text[i]!='%'){out.push_back(text[i]);continue;}
        if(i+2>=text.size())throw Fault("--port-menu has a truncated escape");
        unsigned value=0;
        const auto parsed=std::from_chars(text.data()+i+1,text.data()+i+3,value,16);
        if(parsed.ec!=std::errc{} || parsed.ptr!=text.data()+i+3)throw Fault("--port-menu has an invalid escape");
        out.push_back(static_cast<char>(value));i+=2;
    }
    return out;
}
inline std::vector<std::string_view> desktop_menu_split(std::string_view text, char separator) {
    std::vector<std::string_view> parts;
    std::size_t start=0;
    for(std::size_t i=0;i<=text.size();++i)
        if(i==text.size() || text[i]==separator){parts.push_back(text.substr(start,i-start));start=i+1;}
    return parts;
}
inline std::vector<DesktopMenuItem> parse_port_menu(std::string_view argument, const PortSettings& settings) {
    std::vector<DesktopMenuItem> items;
    if(argument.empty())return items;
    for(const auto entry:desktop_menu_split(argument,';')) {
        const auto fields=desktop_menu_split(entry,'|');
        if(fields.size()!=9)throw Fault("--port-menu item requires 9 fields");
        DesktopMenuItem item;
        item.id=desktop_menu_decode(fields[0]);
        if(!PortSettings::valid_name(item.id))throw Fault("--port-menu item has an invalid name");
        item.section=desktop_menu_decode(fields[1]);item.label=desktop_menu_decode(fields[2]);
        if(!fields[3].empty())for(const auto choice:desktop_menu_split(fields[3],','))item.choices.push_back(desktop_menu_decode(choice));
        item.help=desktop_menu_decode(fields[4]);
        const auto apply=desktop_menu_decode(fields[5]);
        if(apply!="live" && apply!="next")throw Fault("--port-menu apply requires live or next");
        item.next_launch=apply=="next";
        const auto number=[](std::string_view text) {
            const std::string digits=desktop_menu_decode(text);
            std::int64_t value=0;
            const auto parsed=std::from_chars(digits.data(),digits.data()+digits.size(),value);
            if(parsed.ec!=std::errc{} || parsed.ptr!=digits.data()+digits.size())throw Fault("--port-menu bound requires an integer");
            return value;
        };
        item.min=number(fields[6]);item.max=number(fields[7]);item.step=number(fields[8]);
        if(item.min>item.max)throw Fault("--port-menu bounds are reversed");
        if(item.step<1 || (item.max-item.min)%item.step)throw Fault("--port-menu step must divide max - min");
        if(!item.choices.empty() && item.choices.size()!=static_cast<std::uint64_t>((item.max-item.min)/item.step)+1)
            throw Fault("--port-menu choices require one label per reachable value");
        const auto found=settings.values.find(item.id);
        if(found==settings.values.end())throw Fault("--port-menu item "+item.id+" has no --port-setting value");
        item.value=std::clamp(found->second,item.min,item.max);
        if(item.label.empty())item.label=item.id;
        items.push_back(std::move(item));
    }
    return items;
}

} // namespace pce
