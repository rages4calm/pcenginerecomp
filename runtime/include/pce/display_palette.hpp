#pragma once
#include "pce/runtime.hpp"
#include "pce/video.hpp"
#include <array>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

namespace pce {
// A presentation-only VCE palette: 512 RGB triples indexed by the 9-bit VCE
// colour (GGGRRRBBB), in Mednafen's .pal layout (1536 bytes; a 3072-byte file's
// second half, its greyscale table, is ignored). It never changes guest state,
// guest frames, --frame-out captures or reference comparisons.
//
// Guest frames arrive as RGB in vce_rgb's standard levels floor(n*255/7). Each
// pixel whose three channels are all standard levels maps back to exactly one
// VCE colour and takes the palette's entry; any other pixel (greyscale mode,
// port-renderer blends, effects) is left as it is.
struct DisplayPalette {
    std::array<std::uint8_t,1536> rgb{};
};

inline DisplayPalette load_display_palette(const std::string& path) {
    // UTF-8 like every other host path; a plain string is the ANSI code page on Windows.
    std::ifstream file(std::filesystem::path(std::u8string(path.begin(),path.end())),std::ios::binary);
    if(!file)throw Fault("display palette file cannot be opened");
    std::vector<char> bytes;
    bytes.reserve(3073);
    char value;
    while(bytes.size()<=3072 && file.get(value))bytes.push_back(value);
    if(bytes.size()!=1536 && bytes.size()!=3072)
        throw Fault("display palette requires a 1536- or 3072-byte Mednafen .pal file");
    DisplayPalette palette;
    for(unsigned i=0;i<1536;++i)palette.rgb[i]=static_cast<std::uint8_t>(bytes[i]);
    return palette;
}

inline void apply_display_palette(const DisplayPalette& palette, VideoFrame& frame) {
    // Byte value -> three-bit level, or 8 when the value is not a standard level.
    static const auto levels=[] {
        std::array<std::uint8_t,256> table;table.fill(8);
        for(unsigned n=0;n<8;++n)table[n*255/7]=static_cast<std::uint8_t>(n);
        return table;
    }();
    auto* pixel=frame.rgb.data();
    for(std::size_t i=0,count=frame.rgb.size()/3;i<count;++i,pixel+=3) {
        const unsigned r=levels[pixel[0]],g=levels[pixel[1]],b=levels[pixel[2]];
        if((r|g|b)&8)continue;
        const auto* entry=&palette.rgb[3*((g<<6)|(r<<3)|b)];
        pixel[0]=entry[0];pixel[1]=entry[1];pixel[2]=entry[2];
    }
}
} // namespace pce
