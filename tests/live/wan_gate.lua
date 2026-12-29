-- Single-thread WAN lab only. On release, give older requests a head
-- start. Never wait on a predecessor that could have disconnected.
local waiting = 0
local opened = nil
local function now_ms()
    local now = core.now()
    return now.sec * 1000 + math.floor(now.usec / 1000)
end

core.register_action("wan_gate", {"http-req"}, function(txn)
    local rank = nil
    for i = 1, 2400 do
        local route = txn:get_var("proc.route")
        if route == "a" or route == "b" then
            if waiting == 0 then
                txn:set_var("txn.route", route)
                return
            end
            local now = now_ms()
            opened = opened or now
            local due = opened + math.min(250, (rank or waiting) * 6)
            if now >= due then
                if now >= opened + math.min(250, waiting * 6) then
                    waiting = 0
                end
                txn:set_var("txn.route", route)
                return
            end
            core.msleep(due - now)
        else
            if opened then
                waiting = 0
                opened = nil
            end
            if not rank then
                rank = waiting
                waiting = waiting + 1
            end
            core.msleep(2)
        end
    end
end)
