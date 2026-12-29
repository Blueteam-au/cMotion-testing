-- A lease only delays incoming writes. Re-read the gate after the delay
-- so a request cannot dispatch to a route selected before a concurrent hold.
local function now_ms()
    local now = core.now()
    return now.sec * 1000 + math.floor(now.usec / 1000)
end

local function limits(lease)
    local job, expiry, delay = lease:match("^([0-9a-f]+)_(%d+)_(%d+)$")
    if not job then
        job, expiry, delay = lease:match("^([0-9a-f]+)_(%d+)_(%d+)_%d+$")
    end
    return job, tonumber(expiry), tonumber(delay)
end

core.register_action("pace", {"http-req"}, function(txn)
    local lease = txn:get_var("proc.pace") or "off"
    local job, expiry, delay = limits(lease)
    if not job or delay == 0 then return end
    local start = now_ms()
    if expiry - start > 30000 then return end
    -- A sleeping write must be able to finish on the source when C4
    -- releases pacing just before hold. A replacement can shorten this
    -- wait but can never extend it. Bound the loop even on a clock step.
    local deadline = math.min(expiry, start + delay, start + 250)
    for _ = 1, 25 do
        local left = deadline - now_ms()
        if left <= 0 then return end
        core.msleep(math.min(left, 10))
        local current = txn:get_var("proc.pace") or "off"
        if current ~= lease then
            local next_job, next_expiry, next_delay = limits(current)
            if next_job ~= job or next_delay == 0 then return end
            deadline = math.min(deadline, next_expiry, start + next_delay)
            lease = current
        end
    end
end)

core.register_action("gate", {"http-req", "tcp-req"}, function(txn)
    local route = txn:get_var("proc.route")
    for i = 1, 2400 do
        if route == "a" or route == "b" then
            txn:set_var("txn.route", route)
            return
        end
        core.msleep(5)
        route = txn:get_var("proc.route")
    end
end)
