import sys, json, time, shutil, os
sys.path.insert(0, "/home/claude/ocr_v1"); sys.path.insert(0, "/home/claude/ocr_v1/tests")
import make_samples
from app.core import Core
D = "/tmp/data1000"; shutil.rmtree(D, ignore_errors=True)
core = Core(D, {})
ss = make_samples.build()
base = []
for n, d, t in ss:
    r = core.add(n, d)[0]; base.append((r["sha"], n, d))
t0 = time.time(); core.enqueue(); core.wait(); print("base procesada", round(time.time() - t0), "s;", len(base), "docs", flush=True)
rows = {s: core.q("SELECT engine, ts, data, error FROM results WHERE sha=?", (s,)) for s, _, _ in base}
marks = {s: core.q("SELECT engine, ver FROM marks WHERE sha=?", (s,)) for s, _, _ in base}
N = 1000; i = 0; t0 = time.time()
while len(core.q("SELECT sha FROM docs")) < N:
    s0, n, d = base[i % len(base)]; i += 1
    ext = n.rsplit(".", 1)[-1].lower()
    tail = {"pdf": b"\n%%clon" , "xml": b"<!-- c -->", "png": b"", "jpg": b""}.get(ext, b"\n")
    blob = d + tail + str(i).encode()
    r = core.add(f"lote/f{i:04d}_{n}", blob)[0]
    if r.get("duplicate"): continue
    sha = r["sha"]
    for e, ts, data, err in rows[s0]:
        if data:
            j = json.loads(data); j.setdefault("fields", {})["numero"] = f"F{i % 900:03d}-{10000000 + i}"
            data = json.dumps(j, ensure_ascii=False)
        core.q("INSERT OR REPLACE INTO results VALUES(?,?,?,?,?)", (sha, e, ts, data, err))
    for e, v in marks[s0]:
        core.q("INSERT OR REPLACE INTO marks VALUES(?,?,?)", (sha, e, v))
    if i % 200 == 0: print(i, round(time.time() - t0), "s", flush=True)
print("total docs", len(core.q("SELECT sha FROM docs")), "results", core.q("SELECT count(*) FROM results")[0][0], flush=True)
