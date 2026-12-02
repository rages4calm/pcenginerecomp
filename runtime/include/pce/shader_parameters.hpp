#pragma once
#include <algorithm>
#include <array>
#include <cmath>

namespace pce {
// Presentation percentages, independent of guest colors, clocks and state.
// Defaults reproduce the original presets. A zero effect strength disables it.
// dedither resolves one-pixel horizontal dithering before sampling (#109); off
// by default, and the shader's sampling is then unchanged.
//
// Monitor grade: contrast (50..200 %) around mid-grey, gamma (50..200, as
// gamma x 100; above 100 brightens midtones) and white point temperature
// (4000..12000 K; 6500 is neutral). The defaults are the identity.
struct ShaderParameters {
    unsigned scanline=24, mask=22, grid=26, vignette=8;
    unsigned brightness=100, saturation=100;
    unsigned dedither=0;
    unsigned contrast=100, gamma=100, temperature=6500;
    bool operator==(const ShaderParameters&) const=default;
    bool valid() const {
        return scanline<=100 && mask<=100 && grid<=100 && vignette<=100 &&
               brightness<=200 && saturation<=200 && dedither<=100 &&
               contrast>=50 && contrast<=200 && gamma>=50 && gamma<=200 &&
               temperature>=4000 && temperature<=12000 && temperature%100==0;
    }
    std::array<float,8> uniforms() const {
        return {scanline/100.0f,mask/100.0f,grid/100.0f,vignette/100.0f,
                brightness/100.0f,saturation/100.0f,dedither/100.0f,0.0f};
    }
    // Per-channel white-balance multipliers for a temperature, normalised so
    // 6500 K is exactly (1,1,1) and the brightest channel is 1. A smooth
    // approximation of a blackbody's sRGB colour (curve fit published by
    // Tanner Helland), adequate for a monitor-style warm/cool control.
    static std::array<float,3> temperature_tint(unsigned kelvin) {
        const auto colour=[](double k) {
            const double t=k/100.0;
            const double r=t<=66 ? 255.0:329.698727446*std::pow(t-60.0,-0.1332047592);
            const double g=t<=66 ? 99.4708025861*std::log(t)-161.1195681661:288.1221695283*std::pow(t-60.0,-0.0755148492);
            const double b=t>=66 ? 255.0:t<=19 ? 0.0:138.5177312231*std::log(t-10.0)-305.0447927307;
            return std::array<double,3>{std::clamp(r,0.0,255.0),std::clamp(g,0.0,255.0),std::clamp(b,0.0,255.0)};
        };
        if(kelvin==6500)return {1.0f,1.0f,1.0f};
        const auto target=colour(kelvin),neutral=colour(6500);
        std::array<double,3> ratio{target[0]/neutral[0],target[1]/neutral[1],target[2]/neutral[2]};
        const double peak=std::max({ratio[0],ratio[1],ratio[2]});
        return {float(ratio[0]/peak),float(ratio[1]/peak),float(ratio[2]/peak)};
    }
};
} // namespace pce
