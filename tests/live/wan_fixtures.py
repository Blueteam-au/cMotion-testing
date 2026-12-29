"""Workload names and transport order in the two-host test lab."""
import ipaddress

# Each pair starts from fresh ledgers. Reverse the starting transport
# between repeats to help spot changes in the network over time.
MODES = dict(demo="ssh", ledger2="direct", ledger3="direct", ledger4="ssh",
             db1="direct", db2="ssh", db3="ssh", db4="direct",
             bulk="direct", bulkqueue="ssh", pages1="ssh", pages2="direct",
             entropy1="direct", entropy2="ssh",
             entropy3="ssh", entropy4="direct", entropy5="direct", entropy6="ssh")
EXTRA_TRIALS = ("ledger5", "ledger6", "db5", "db6", "bulk3", "pages3", "entropy7", "entropy8", "entropy9")
CUTOVER_NAMES = (*MODES, *EXTRA_TRIALS)
WAN_NAMES = (*CUTOVER_NAMES, "sqlite", "sqlmap", "sqlring", "sqlqueue")
HUGE_SQL = ("entropy3", "entropy4", "entropy5", "entropy6", "entropy8", "entropy9")
ENTROPY = ("entropy1", "entropy2", "entropy7", *HUGE_SQL)
HUGE = ("pages1", "pages2", "pages3")


def private_peers(config):
    a, b = (ipaddress.IPv4Address(config["nodes"][n]["address"]) for n in "ab")
    ranges = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
    if a == b or not all(any(addr in subnet for subnet in ranges) for addr in (a, b)):
        raise ValueError("expected distinct private tunnel addresses")
    return a, b
