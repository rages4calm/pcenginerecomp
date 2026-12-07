#pragma once
#include <cstdint>
#include <memory>
#include <span>

namespace pce {
struct AudioHostStats {
    // dropped_frames counts every discarded frame: those cleared on pause or
    // resume, submitted while paused, and trimmed on overflow (#207).
    std::uint64_t submitted_frames=0, dropped_frames=0, clears=0, pauses=0;
    std::uint64_t trims=0, trimmed_frames=0;
    double rate_ratio=1;  // Playback rate steering the queue to its target.
    std::uint64_t queued_frames=0, peak_queue_frames=0, queued_bytes=0;
    unsigned input_rate=0,input_channels=0,input_format=0;
    unsigned stream_output_rate=0,stream_output_channels=0,stream_output_format=0;
    unsigned device_rate=0,device_channels=0,device_format=0,device_sample_frames=0;
};

// Main-thread PCM presentation only; the SDL audio thread never calls guest
// code. The bound covers selected-rate pending stream input frames, not
// OS/device latency. SDL may independently convert to the queried device spec.
class AudioHost {
public:
    static constexpr unsigned sample_rate=44100, max_queue_frames=4410;
    // #207: the queue is steered to half its bound by playing up to 0.5%
    // faster or slower (inaudible; never a gap), so host and device clock
    // drift and short stalls do not fill it. A submission that would still
    // overflow keeps the frames that fit and trims only the rest, rather than
    // clearing the whole queue (up to 100 ms of silence).
    static constexpr unsigned target_queue_frames=max_queue_frames/2;
    static constexpr double max_rate_adjust=0.005;
    static double rate_ratio(std::uint64_t queued_frames);
    explicit AudioHost(unsigned input_rate=sample_rate);
    ~AudioHost();
    AudioHost(const AudioHost&)=delete;
    AudioHost& operator=(const AudioHost&)=delete;
    // Interleaved native-endian signed-16 stereo. Invalid shapes are refused
    // before changing statistics or queue contents. No wait for device drain.
    void submit(std::span<const std::int16_t> stereo);
    void set_paused(bool paused);
    // Refreshes queued counts from SDL, rather than estimating consumption.
    const AudioHostStats& stats() const;
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
} // namespace pce
