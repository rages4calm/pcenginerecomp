#pragma once
#include "pce/checkpoint.hpp"
#include <filesystem>
#include <string>
#include <optional>
#include <vector>

namespace pce {
// Enhanced host state is separately versioned; pristine envelopes keep v1.
struct CheckpointAdapterBinding {
    std::string binding_sha256;
    std::uint32_t state_bytes=0;
};
struct CheckpointAdapterState {
    std::string binding_sha256;
    std::vector<std::uint8_t> state;
};
// An open resumable System Card routine (#202), as FirmwareSuspension holds it.
struct CheckpointFirmwareSuspension {
    std::uint8_t service=0;
    std::uint16_t pc=0;
    std::uint8_t sp=0, depth=0;
    bool operator==(const CheckpointFirmwareSuspension&) const=default;
};
// Host recipe cursors, never native pointers, file handles or SDL objects.
struct CheckpointHostState {
    std::array<std::uint16_t,5> scripted{}, remote{};
    std::uint64_t input_applied=0, memory_requests=0, memory_changes=0;
    std::uint64_t source_wav_frames=0;
    std::uint64_t next_poll=0;
    std::optional<CheckpointAdapterState> adapter;
    // Empty in every checkpoint saved outside a suspended firmware wait, which
    // then keeps its earlier byte-identical format (schema 1 or 2).
    std::vector<CheckpointFirmwareSuspension> firmware_suspensions;
};
struct CheckpointFile {
    std::unique_ptr<MachineCheckpoint> machine;
    CheckpointHostState host;
    std::string sha256, payload_sha256;
};
bool checkpoint_hex_identity(const std::string&);
std::filesystem::path checkpoint_path(const std::filesystem::path& directory,const std::string& name);
std::string checkpoint_hash(std::span<const std::uint8_t>);
// Canonical HOST bytes, including the separately versioned adapter envelope.
// This is the same representation used by save_checkpoint_file, without CORE.
std::vector<std::uint8_t> encode_checkpoint_host(const CheckpointHostState&);
// Exclusive new file. Caller supplies exact independently checked host identity.
CheckpointFile save_checkpoint_file(const std::filesystem::path&,const std::string& identity,
                                    const Bus&,const Cpu&,const CheckpointHostState&);
// No live mutation. Header, identity, digest and full payload validate first.
CheckpointFile load_checkpoint_file(const std::filesystem::path&,const std::string& identity,const Bus&,
                                    const std::string& expected_file_sha256={},
                                    const CheckpointAdapterBinding* expected_adapter=nullptr);
} // namespace pce
