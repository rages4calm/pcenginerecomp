-- PCEHawk access-stream producer for pcerecomp.trace_divergence (pce-access-stream-1).
--
-- Run in BizHawk 2.3.1 with the movie loaded and playing. It records the bus
-- accesses BizHawk reports through event.onmemoryread/onmemorywrite for a frame
-- window, with the CPU clock and the registers BizHawk shows at the callback,
-- then writes one tab-separated stream and stops.
--
-- Settings come from a small file named by the PCE_ACCESS_STREAM environment
-- variable, or else pce_access_stream.cfg next to this script:
--   output=C:\path\reference.tsv      (a new file)
--   first_frame=10000
--   last_frame=10002
--   watch=2000,2001                   (1..64 hex addresses; required)
--   ticks_per_unit=3                  (BizHawk clock unit in master ticks)
--
-- Limits, stated so nobody mistakes this for more than it is:
-- * Registers come from emu.getregister at callback time; PC may already point
--   past the accessing instruction. The comparator pairs by order, so this
--   affects only the per-PC cost summary's labels.
-- * The clock is emu.totalexecutedcycles(); its unit is a setting, because the
--   right master-tick scale for PCEHawk's counter must be measured, not assumed.
-- * BizHawk 2.3.1 passes no address or value to memory callbacks, so only
--   watched addresses can be recorded, and each value is a System Bus peek after
--   the access: right for RAM, wrong for read-sensitive I/O registers.
-- Not verified against a real game window in this repository; see docs/REFERENCE_COMPARISON.md.

local function blank(character)
  local code = string.byte(character)
  return code == 32 or code == 9 or code == 10 or code == 13
end

local function trim(text)
  local first, last = 1, string.len(text)
  while first <= last and blank(string.sub(text, first, first)) do first = first + 1 end
  while last >= first and blank(string.sub(text, last, last)) do last = last - 1 end
  return string.sub(text, first, last)
end

local function split(text)
  local items, start = {}, 1
  while start <= string.len(text) do
    local comma = string.find(text, ",", start, true) or (string.len(text) + 1)
    local item = trim(string.sub(text, start, comma - 1))
    if item ~= "" then items[#items + 1] = item end
    start = comma + 1
  end
  return items
end

local function settings()
  local path = os.getenv("PCE_ACCESS_STREAM")
  if path == nil or path == "" then
    -- BizHawk runs a script with its own folder as the working directory.
    path = "pce_access_stream.cfg"
  end
  local values = { watch = "", ticks_per_unit = "3" }
  local file = assert(io.open(path, "r"), "settings file not found: " .. path)
  -- Read the whole file and split by hand: in BizHawk 2.3.1 file:lines() fails
  -- at end of file and some string patterns are refused.
  local text = file:read("*a") or ""
  file:close()
  local start = 1
  while start <= string.len(text) do
    local stop = string.find(text, "\n", start, true) or (string.len(text) + 1)
    local line = string.sub(text, start, stop - 1)
    local equals = string.find(line, "=", 1, true)
    if equals ~= nil then values[trim(string.sub(line, 1, equals - 1))] = trim(string.sub(line, equals + 1)) end
    start = stop + 1
  end
  assert(values.output and values.first_frame and values.last_frame, "output, first_frame and last_frame are required")
  return values
end

local config = settings()
local first, last = tonumber(config.first_frame), tonumber(config.last_frame)
assert(io.open(config.output, "r") == nil, "output already exists: " .. config.output)
local rows, recording, limit = {}, false, 5000000

local function register(name)
  local ok, value = pcall(emu.getregister, name)
  if ok and value ~= nil then return value end
  return 0
end

local peeking = false

local function record(direction, address, value)
  if not recording or peeking then return end
  if #rows >= limit then error("access stream limit reached") end
  if value == nil then
    -- The peek itself fires this read callback again; ignore that re-entry.
    peeking = true
    value = memory.read_u8(address, "System Bus")
    peeking = false
  end
  rows[#rows + 1] = string.format("%d\t%s\t%X\t%X\t%X\t%X\t%X\t%04X\t%X",
    emu.totalexecutedcycles(), direction, register("PC") % 65536, register("A") % 256,
    register("X") % 256, register("Y") % 256, register("S") % 256, address % 65536, value % 256)
end

-- BizHawk 2.3.1 calls memory callbacks with no arguments, so a callback cannot
-- learn which address or value it saw. Each watched address therefore gets its
-- own callback, and the value is peeked after the access.
local function attach(address)
  event.onmemoryread(function() record("R", address, nil) end, address)
  event.onmemorywrite(function() record("W", address, nil) end, address)
end

local watched = split(config.watch)
assert(#watched > 0 and #watched <= 64, "watch must list 1..64 hex addresses (BizHawk 2.3.1 callbacks carry no address)")
for _, text in ipairs(watched) do attach(tonumber(text, 16)) end

while true do
  local frame = emu.framecount()
  recording = frame >= first and frame <= last
  if frame > last then break end
  emu.frameadvance()
end

local out = assert(io.open(config.output, "w"))
out:write("# pce-access-stream-1 ticks_per_unit=" .. config.ticks_per_unit .. " source=pcehawk-2.3.1-lua frames=" ..
  first .. "-" .. last .. "\n")
for _, row in ipairs(rows) do out:write(row, "\n") end
out:close()
print("pce_access_stream: wrote " .. #rows .. " accesses to " .. config.output)
if not pcall(client.exit) then client.pause() end
