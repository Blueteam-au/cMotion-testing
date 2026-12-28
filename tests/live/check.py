"""Drive consecutive moves, recording client timings and checking ledger continuity."""
import gzip
import hashlib
import http.client
import itertools
import json
import subprocess
import sys
import time
from pathlib import Path


def snapshot(host):
    conn = http.client.HTTPConnection(host, 18080, timeout=15)
    conn.request("GET", "/verify")
    r = conn.getresponse()
    if r.status != 200:
        raise RuntimeError(r.status)
    fields = r.read().decode().split()
    conn.close()
    return fields


def verify(d):
    rows = d["rows"]
    initial = d["initial"]
    final = d["final"]
    failures = [r for r in rows if r[3] == "error"]
    if failures:
        raise ValueError(f"{len(failures)} failures: {failures[:3]}")
    if {r[4] for r in rows} != {initial[0]} or final[0] != initial[0]:
        raise ValueError("process restarted")
    if final[4] != initial[4] or final[6] != initial[6]:
        raise ValueError("random payload changed in RAM or on disk")
    writes = sorted((r for r in rows if r[0] != "/ping"), key=lambda r: r[5])
    if {r[0] for r in writes} != {f"/op/{i}" for i in range(len(writes))}:
        raise ValueError("missing or duplicate write")
    ring = bytearray(8 * 2**20)
    ledger = hashlib.sha256()
    state = bytes.fromhex(initial[2])
    seq = int(initial[1])
    for row in writes:
        seq += 1
        state = hashlib.sha256(state + row[0].encode()).digest()
        if row[5:] != [seq, state.hex(), seq * 4096]:
            raise ValueError(f"state or file position mismatch at {seq}")
        ledger.update(state * 128)
        offset = (seq % 128) * 65536
        ring[offset:offset + 65536] = state * 2048
    if final[1:4] != [str(seq), state.hex(), str(seq * 4096)]:
        raise ValueError("unexpected final state")
    if (not int(initial[1]) or len(writes) >= 128) and final[5] != hashlib.sha256(ring).hexdigest():
        raise ValueError("RAM ring differs")
    if not int(initial[1]) and final[7] != ledger.hexdigest():
        raise ValueError("ledger content differs")
    summary = dict(writes=len(writes), pings=len(rows)-len(writes), errors=0,
                   fullLedgerVerified=not int(initial[1]), maxLatency=max(r[2]-r[1] for r in rows))
    for name,stream in [("writes",writes),("pings",[r for r in rows if r[0]=="/ping"])]:
        ordered = sorted(stream, key=lambda r:r[2])
        groups = [(host,list(group)) for host,group in itertools.groupby(ordered,key=lambda r:r[3])]
        if [host for host,_ in groups] != d["route"]:
            raise ValueError(f"unexpected backend order on {name}")
        summary[name+"MaxGap"] = max(y[2]-x[2] for x,y in itertools.pairwise(ordered))
        summary[name+"Cutovers"] = [b[1][0][2]-a[1][-1][2] for a,b in itertools.pairwise(groups)]
    summary["under5s"] = max(summary["writesMaxGap"],summary["pingsMaxGap"],summary["maxLatency"]) < 5
    return summary


def run(path, count, rate):
    if path.exists():
        raise FileExistsError(path)
    cfg = json.loads(Path("/etc/c4-migrate/config.json").read_text())
    host = cfg["nodes"]["a"]["address"]
    source = json.loads(subprocess.check_output(["c4-migrate","status"]))["owners"]["demo"]["node"]
    d = dict(rate=rate,initial=snapshot(host),route=[source],moves=[])
    with subprocess.Popen(["python3","client.py",host,str(rate)],stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE,text=True) as client:
        if client.stdout.readline().strip() != "ready":
            raise RuntimeError("client did not start")
        try:
            for i in range(count):
                target = "b" if d["route"][-1]=="a" else "a"
                result = subprocess.check_output(["c4-migrate","move","demo",target])
                job = json.loads(result)["last"]
                d["moves"].append(job)
                d["route"].append(target)
                print(f"{i+1} -> {target}",job["durationMs"],job["bytes"],flush=True)
                time.sleep(1)
        finally:
            d["rows"] = json.loads(client.communicate(input="stop\n",timeout=40)[0])
    d["final"]=snapshot(host)
    with gzip.open(path,"xt") as f:
        json.dump(d,f)
    return d


if __name__=="__main__":
    file=Path(sys.argv[1])
    if len(sys.argv)==2:
        with gzip.open(file,"rt") as f:
            trace=json.load(f)
    else:
        trace=run(file,int(sys.argv[2]),int(sys.argv[3]))
    summary=verify(trace)
    print(json.dumps(summary,indent=2))
    if not summary["under5s"]:
        sys.exit("missed target")
