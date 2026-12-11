local now = redis.call("TIME")
local now_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
local rpm_capacity, rpm_refill = tonumber(ARGV[1]), tonumber(ARGV[2])
local tpm_capacity, tpm_refill = tonumber(ARGV[3]), tonumber(ARGV[4])
local req_cost, token_cost = tonumber(ARGV[5]), tonumber(ARGV[6])
local ttl_seconds = tonumber(ARGV[7])

local function available(key, capacity, refill)
    local bucket = redis.call("HMGET", key, "tokens", "ts")
    if not bucket[1] then
        return capacity
    end
    local elapsed = math.max(0, now_ms - tonumber(bucket[2])) / 1000
    return math.min(capacity, tonumber(bucket[1]) + elapsed * refill)
end

local rpm = available(KEYS[1], rpm_capacity, rpm_refill)
local tpm = available(KEYS[2], tpm_capacity, tpm_refill)
if rpm < req_cost or tpm < token_cost then
    local rpm_wait = math.ceil((req_cost - rpm) * 1000 / rpm_refill)
    local tpm_wait = math.ceil((token_cost - tpm) * 1000 / tpm_refill)
    return {0, math.max(1, rpm_wait, tpm_wait), math.floor(rpm), math.floor(tpm)}
end

rpm, tpm = rpm - req_cost, tpm - token_cost
redis.call("HSET", KEYS[1], "tokens", rpm, "ts", now_ms)
redis.call("EXPIRE", KEYS[1], ttl_seconds)
redis.call("HSET", KEYS[2], "tokens", tpm, "ts", now_ms)
redis.call("EXPIRE", KEYS[2], ttl_seconds)
return {1, 0, math.floor(rpm), math.floor(tpm)}
