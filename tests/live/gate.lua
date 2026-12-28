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
