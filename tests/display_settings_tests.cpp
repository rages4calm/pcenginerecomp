#include "pce/desktop.hpp"
#include "pce/runtime.hpp"
#include <SDL3/SDL.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <vector>

namespace {
unsigned checks=0;
void require(bool good,const char* message) {++checks;if(!good)throw pce::Fault(message);}
template<class F>void refuses(F operation) {
    ++checks;try{operation();}catch(const pce::Fault&){return;}throw pce::Fault("expected settings refusal");
}
void event(pce::DesktopHost& host,SDL_EventType type) {
    SDL_Event value{};value.type=type;value.window.windowID=host.window_id();
    require(SDL_PushEvent(&value),"push window event");
}
void key(pce::DesktopHost& host,bool down,bool repeat=false) {
    SDL_Event value{};value.type=down ? SDL_EVENT_KEY_DOWN:SDL_EVENT_KEY_UP;
    value.key.windowID=host.window_id();value.key.scancode=SDL_SCANCODE_RETURN;
    value.key.down=down;value.key.repeat=repeat;
    require(SDL_PushEvent(&value),"push confirmation key");
}
// #200: authored window icons in each accepted form open a hidden window;
// malformed files are refused before any window exists.
std::vector<std::uint8_t> read_all(const std::filesystem::path& path) {
    std::ifstream in(path,std::ios::binary);return {std::istreambuf_iterator<char>(in),{}};
}
void write_all(const std::filesystem::path& path,const std::vector<std::uint8_t>& bytes) {
    std::ofstream out(path,std::ios::binary);out.write(reinterpret_cast<const char*>(bytes.data()),static_cast<std::streamsize>(bytes.size()));
}
std::vector<std::uint8_t> ico(const std::vector<std::vector<std::uint8_t>>& frames,const std::vector<unsigned>& sizes) {
    std::vector<std::uint8_t> out{0,0,1,0,static_cast<std::uint8_t>(frames.size()),0};
    std::size_t offset=6+16*frames.size();
    for(std::size_t i=0;i<frames.size();++i) {
        const auto size=frames[i].size();
        const std::uint8_t side=static_cast<std::uint8_t>(sizes[i]==256 ? 0:sizes[i]);
        out.insert(out.end(),{side,side,0,0,1,0,32,0});
        for(unsigned b=0;b<4;++b)out.push_back(static_cast<std::uint8_t>(size>>(8*b)));
        for(unsigned b=0;b<4;++b)out.push_back(static_cast<std::uint8_t>(offset>>(8*b)));
        offset+=size;
    }
    for(const auto& frame:frames)out.insert(out.end(),frame.begin(),frame.end());
    return out;
}
void window_icons() {
    const auto dir=std::filesystem::temp_directory_path()/"pce-window-icon-test";
    std::filesystem::create_directories(dir);
    SDL_Surface* surface=SDL_CreateSurface(16,16,SDL_PIXELFORMAT_ARGB8888);
    require(surface!=nullptr,"create authored icon surface");
    SDL_FillSurfaceRect(surface,nullptr,0xFFCC3300);
    require(SDL_SaveBMP(surface,(dir/"icon.bmp").string().c_str()),"save authored BMP icon");
#if SDL_VERSION_ATLEAST(3,4,0)
    require(SDL_SavePNG(surface,(dir/"icon.png").string().c_str()),"save authored PNG icon");
#endif
    SDL_DestroySurface(surface);
    // A 32-bit DIB frame: BITMAPINFOHEADER with doubled height, pixels, AND mask.
    std::vector<std::uint8_t> dib(40);
    const auto put=[&](std::size_t at,std::uint32_t value,unsigned bytes){for(unsigned b=0;b<bytes;++b)dib[at+b]=static_cast<std::uint8_t>(value>>(8*b));};
    put(0,40,4);put(4,32,4);put(8,64,4);put(12,1,2);put(14,32,2);
    for(unsigned i=0;i<32*32;++i)dib.insert(dib.end(),{0x00,0x33,0xCC,0xFF});
    dib.insert(dib.end(),32*4,0);  // AND mask: 32 rows of 4 bytes.
    write_all(dir/"dib.ico",ico({dib},{32}));
    std::vector<std::string> accepted{(dir/"icon.bmp").string(),(dir/"dib.ico").string()};
#if SDL_VERSION_ATLEAST(3,4,0)
    write_all(dir/"png.ico",ico({read_all(dir/"icon.bmp"),read_all(dir/"icon.png")},{8,16}));  // Largest frame is the PNG.
    accepted.push_back((dir/"icon.png").string());accepted.push_back((dir/"png.ico").string());
#endif
    for(const auto& path:accepted) {
        pce::DesktopHost host({.hidden=true,.paced=false,.window_icon=path});
        require(host.window_id()!=0,"window with an icon did not open");
        // SDL's dummy driver cannot show icons; a real driver must accept it.
        const char* driver=SDL_GetCurrentVideoDriver();
        require(host.window_icon_set() || (driver && std::string(driver)=="dummy"),"platform refused the window icon");
    }
    write_all(dir/"junk.ico",{1,2,3,4,5,6,7,8});
    write_all(dir/"short.ico",{0,0,1,0,2,0,32,32});
    auto broken=ico({dib},{32});broken[6+12]=0xFF;broken[6+13]=0xFF;  // Frame offset past the end.
    write_all(dir/"outside.ico",broken);
    for(const char* name:{"junk.ico","short.ico","outside.ico","missing.png"})
        refuses([&]{pce::DesktopHost bad({.hidden=true,.paced=false,.window_icon=(dir/name).string()});});
    std::filesystem::remove_all(dir);
}
}
int main() {
    window_icons();
    pce::ShaderParameters params;
    require(params.valid(),"default shader settings invalid");
    const auto uniforms=params.uniforms();
    require(uniforms[0]==0.24f && uniforms[1]==0.22f && uniforms[2]==0.26f && uniforms[3]==0.08f &&
            uniforms[4]==1.0f && uniforms[5]==1.0f && uniforms[6]==0.0f,"default uniform values differ");
    for(auto member:{&pce::ShaderParameters::scanline,&pce::ShaderParameters::mask,
                    &pce::ShaderParameters::grid,&pce::ShaderParameters::vignette,&pce::ShaderParameters::dedither}) {
        auto bounded=params;bounded.*member=100;require(bounded.valid(),"effect boundary rejected");
        bounded.*member=101;require(!bounded.valid(),"effect overflow admitted");
    }
    for(auto member:{&pce::ShaderParameters::brightness,&pce::ShaderParameters::saturation}) {
        auto bounded=params;bounded.*member=200;require(bounded.valid(),"color boundary rejected");
        bounded.*member=201;require(!bounded.valid(),"color overflow admitted");
    }
    {   // Monitor grade bounds and the temperature tint.
        auto graded=params;graded.contrast=50;graded.gamma=200;graded.temperature=4000;require(graded.valid(),"grade boundary rejected");
        graded.contrast=49;require(!graded.valid(),"contrast underflow admitted");graded.contrast=201;require(!graded.valid(),"contrast overflow admitted");
        graded.contrast=100;graded.gamma=49;require(!graded.valid(),"gamma underflow admitted");
        graded.gamma=100;graded.temperature=12100;require(!graded.valid(),"temperature overflow admitted");
        graded.temperature=6550;require(!graded.valid(),"temperature off the 100 K grid admitted");
        const auto neutral=pce::ShaderParameters::temperature_tint(6500);
        require(neutral==std::array<float,3>{1.0f,1.0f,1.0f},"6500 K is not neutral");
        const auto warm=pce::ShaderParameters::temperature_tint(4000),cool=pce::ShaderParameters::temperature_tint(12000);
        require(warm[0]==1.0f && warm[2]<warm[1] && warm[1]<1.0f,"4000 K is not warm");
        require(cool[2]==1.0f && cool[0]<cool[1] && cool[1]<1.0f,"12000 K is not cool");
    }
    {   // Display palette: standard levels map through the table; anything else is untouched.
        pce::DisplayPalette palette;
        for(unsigned i=0;i<512;++i){palette.rgb[3*i]=static_cast<std::uint8_t>(i>>1);palette.rgb[3*i+1]=static_cast<std::uint8_t>(i&255);palette.rgb[3*i+2]=static_cast<std::uint8_t>(i>>8);}
        // Colour $1FF (white) -> entry 511; colour $038 (red 7) -> 56; a port blend (100,100,100) stays.
        pce::VideoFrame frame{3,1,{255,255,255,255,0,0,100,100,100}};
        pce::apply_display_palette(palette,frame);
        require(frame.rgb==std::vector<std::uint8_t>{255,255,1,28,56,0,100,100,100},"display palette mapping differs");
        const auto path=std::filesystem::temp_directory_path()/"pce-display-palette-test.pal";
        for(const auto size:{1536u,3072u,1535u}) {
            {std::ofstream out(path,std::ios::binary);std::vector<char> bytes(size,7);out.write(bytes.data(),bytes.size());}
            if(size==1535u)refuses([&]{pce::load_display_palette(path.string());});
            else require(pce::load_display_palette(path.string()).rgb[1535]==7,"display palette file not read");
        }
        std::filesystem::remove(path);
        const auto unicode=std::filesystem::temp_directory_path()/u8"pce-display-pal\u00e9tte-\u65e5\u672c.pal";
        {std::ofstream out(unicode,std::ios::binary);out<<std::string(1536,'\7');}
        const auto name=unicode.u8string();
        require(pce::load_display_palette(std::string(name.begin(),name.end())).rgb[0]==7,"non-ASCII display palette path not read");
        std::filesystem::remove(unicode);
    }
    {   // A 4K drawable exceeds the readback bound; its screenshot is still saved.
        pce::DesktopHost large({.hidden=true,.paced=false});large.resize_window(3840,2160);large.present({1,1,{1,2,3}});
        const auto shot=std::filesystem::temp_directory_path()/"pce-display-4k-test.png";
        std::filesystem::remove(shot);refuses([&]{(void)large.readback();});
        large.save_screenshot(shot.string());
        require(std::filesystem::file_size(shot)>0,"4K screenshot is empty");std::filesystem::remove(shot);
    }
    params.brightness=201;
    refuses([&]{pce::DesktopHost invalid({.shader_parameters=params});});
    pce::DesktopHost host({.hidden=true,.paced=false});
    host.present({2,2,{255,0,0,0,255,0,0,0,255,255,255,255}});
    host.poll();
    const auto original=host.display_settings();
    auto next=original;next.width=512;next.height=384;next.mode=pce::DisplayMode::square;next.filter=pce::DisplayFilter::linear;
    const auto frames=host.stats().presented;
    host.preview_display(next,1000);
    require(host.display_change_pending() && host.display_settings()==next,"preview not applied");
    refuses([&]{host.preview_display(original);});
    refuses([&]{host.resize_window(256,240);});
    host.cancel_display();
    require(!host.display_change_pending() && host.display_settings()==original,"cancel did not restore settings");
    refuses([&]{host.confirm_display();});refuses([&]{host.cancel_display();});
    host.preview_display(next,1000);host.confirm_display();
    require(!host.display_change_pending() && host.display_settings()==next,"confirmed settings lost");
    host.preview_display(original,5);SDL_Delay(12);host.poll();
    require(!host.display_change_pending() && host.display_settings()==next,"timer did not rollback while paused");
    host.preview_display(original,5);SDL_Delay(12);refuses([&]{host.confirm_display();});
    require(host.display_settings()==next,"expired confirmation committed");
    host.preview_display(original,1000);event(host,SDL_EVENT_WINDOW_FOCUS_LOST);host.poll();
    require(!host.display_change_pending() && host.display_settings()==next,"focus loss did not rollback");
    event(host,SDL_EVENT_WINDOW_FOCUS_GAINED);host.poll();
    host.preview_display(original,1000);key(host,true);host.poll();
    require(!host.display_change_pending() && host.buttons()==0,"confirmation leaked guest input");
    key(host,true,true);host.poll();
    for(unsigned slot=0;slot<5;++slot)require(host.buttons(slot)==0,"confirmation repeat leaked to guest");
    key(host,false);host.poll();
    key(host,true);host.poll();require(host.buttons()==8,"released Run binding did not recover");
    host.preview_display(next,1000);
    require(host.buttons()==0,"held Run persisted into display prompt");
    key(host,false);host.poll();host.cancel_display();
    host.preview_display(next,5);SDL_Delay(12);key(host,true);host.poll();
    require(!host.display_change_pending() && host.buttons()==0,"expired prompt leaked queued confirmation");
    key(host,false);host.poll();
    host.preview_display(next,1000);host.confirm_display();
    for(const unsigned timeout:{0u,30001u})refuses([&]{host.preview_display(original,timeout);});
    auto bad=next;bad.width=127;refuses([&]{host.preview_display(bad);});
    bad=next;bad.mode=static_cast<pce::DisplayMode>(99);refuses([&]{host.preview_display(bad);});
    require(host.stats().presented==frames,"settings aged guest publication/input pulses");
    require(host.renderer_backend()=="software","dummy test used unexpected renderer");
    refuses([&]{host.set_shader_parameters(params);});
    host.set_shader_parameters({.brightness=0});
    require(host.display_settings()==next,"shader parameters changed window settings");
    std::cout<<checks<<" authored display confirmation/rollback/shader-bound checks passed\n";
}
