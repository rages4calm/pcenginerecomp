# Comparing against a reference emulator

These tools find where this toolkit's execution first differs from an
independent emulator running the same input. Agreement between this runtime and
this emitter is internal evidence only; an independent core is needed to detect
shared runtime defects.

Keep external observations private: raw RAM/VRAM, pictures and guest code can
contain copyrighted assets. Public regression tests use authored fixtures.
Never import an emulator's foreign savestate into a toolkit checkpoint or
mutate guest state to make a comparison pass.

## Shared frame-evidence tools

`pcerecomp.replay_compare` provides an authored streaming writer and strict
comparator for evidence from a reference emulator and this toolkit:

```sh
python -m pcerecomp.replay_compare .local/reference/frames.jsonl .local/toolkit/frames.jsonl --history 8 --sustained-frames 20 --output .local/comparison.json
```

Exit status is `0` for equal declared raw domains, `1` for a valid comparison
with differences, or `2` for invalid/incomplete evidence. Existing report files
are never overwritten. The result includes the first differing frame/domain/
byte, preceding-frame digests and sustained-difference intervals. It still
validates later evidence after finding an early difference; corruption cannot
hide behind an already known mismatch.

Adapters call `validate_manifest(manifest)` and
`write_evidence(new_directory, manifest, frames)`. Each frame supplies
`{'frame': index, 'blocks': {domain_name: exact_bytes}}`. The manifest binds raw
source and input-recording SHA256 values, each producer's core/settings identity,
the expected contiguous span and named domain sizes/descriptions/origins.
Both sides must declare the same phase contract and domain meanings; their
producer profiles and domain origins may differ and remain in the report.
The phase's `qualification_sha256` references the caller's retained mapping
evidence. It is a caller declaration, not an authenticated certificate or an
automatic proof that two emulators sampled the same instant.

The writer stores consecutive raw blocks in one payload with checked offsets,
rather than creating a file per frame. The canonical JSONL ends with a complete
span/body digest and whole raw-member size/hash closure. The reader checks
every block, terminal member, EOF and operation closure with bounded reads.
Missing/duplicate domains, truncation, growth, links and late member changes
refuse. It never shifts frames or ignores bytes to manufacture equality.

The current tool compares observations supplied by an adapter; it does not
launch an emulator, prove gameplay outcomes or replace native/reference
checkpoint qualification. The authored tests cover malformed streams and
concurrent changes.

## From a differing frame to a differing access

When `replay_compare` names the first differing frame, `pcerecomp.trace_divergence`
narrows it down to a bus access. It rebuilds the method r043v/deepeel uses for
its SNES replays from that project's description; its code is unlicensed and
was not copied. Both sides write the neutral tab-separated
`pce-access-stream-1` format for the same frame window:

- **This toolkit:**
  `python -m pcerecomp.trace_divergence from-bus-trace bus.jsonl --out ours.tsv`
  converts a [software bus trace](BUS_TRACES.md), recorded in master ticks.
- **BizHawk 2.3.1 (PCEHawk):** `scripts/bizhawk/pce_access_stream.lua` records
  watched addresses during playback. Put `pce_access_stream.cfg` beside the script.
  BizHawk runs a script with that folder as the working directory. The file
  holds:
  - `output`: a new file;
  - `first_frame` and `last_frame`;
  - `watch`: 1 to 64 hex addresses;
  - `ticks_per_unit=3`.

  BizHawk 2.3.1 calls memory callbacks with no arguments, so only watched
  addresses can be recorded. Each value is a System Bus peek taken after the
  access, which is right for RAM and wrong for read-sensitive I/O registers.
  The clock is `emu.totalexecutedcycles()`. On an authored HuCARD it read about
  14.47 million at frame 120, which matches 7.16 MHz CPU cycles, so it is three
  master ticks per unit. Registers are read when the callback fires.

```sh
python -m pcerecomp.trace_divergence compare ours.tsv reference.tsv --out report.json [--watch 21FD --common-only --tolerance 24]
```

The report has three parts:

- **First difference.** The first access whose direction, address or value
  differs, with context on both sides.
- **Timing.** Over the agreeing prefix, the first access whose time, relative
  to each stream's start, differs by more than the tolerance. It also lists
  every point where that offset changes (`drift`). The access just before each
  change is the one whose cost differs.
- **Cost summary.** Accesses are paired by the k-th occurrence of
  (PC, A, X, Y, SP), and only when a key occurs equally often on both sides, so
  polling loops cannot mis-pair. For each pair of consecutive paired accesses,
  the difference in elapsed time is charged to the earlier access's PC. PCs are
  ranked by median difference times the number of observations.

The exit status is 0 when nothing differs and 1 when something does. This is
evidence about two observers, not an electrical bus-cycle certificate.

The pieces were checked on authored data:

- the comparator on authored streams;
- the converter on the authored bus-trace fixture;
- the Lua producer on an authored HuC hardware-test ROM in BizHawk 2.3.1.

They have not yet been run together on a real game window.

## Research references

The method follows ideas from
[deepeel at 31528c68](https://github.com/r043v/deepeel/tree/31528c68dacd4fb5e4fd429a10156f56b2dc8e3b)
and
[m0boy at 44c5f890](https://github.com/r043v/m0boy/tree/44c5f89012b963b570e81d149caa7e3397979605).
Thanks to r043v (mk) for sharing these ideas. Deepeel's DSY tools compare named
state blocks and retain a short history around mismatches; its instruction and
I/O traces help distinguish phase differences from changed execution. Its
diagnostic common-prefix comparisons and optional ignores are not adopted as
qualification rules here. M0boy's per-frame component fingerprints do not cover
every machine field, so comparisons here state exactly which raw domains and
phase they checked.
