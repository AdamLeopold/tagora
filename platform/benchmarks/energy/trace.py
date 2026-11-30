"""Power time series: 60 s idle, 15 s OCR load, 60 s after. Diagnoses baseline drift (see PREREG.md).

    python benchmarks/energy/trace.py      # then start bridge.ps1 on the Windows host
"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import meters  # noqa: E402
from run import load_tool  # noqa: E402
from tagora.verify.suites.pdf import PdfSuite  # noqa: E402

tool = load_tool(HERE.parents[0] / "pdf" / "tools" / "tagora-hybrid")
scanned = [c for c in PdfSuite().cases("public") if c.scenario == "scanned"][0]
tool.run({"pdf": str(scanned.files["pdf"])})  # warm-up
c = meters.CpuMeter()


def series(label, seconds, step=1.0, work=None):
    t_end = time.perf_counter() + seconds
    e0, t0 = c.read(), time.perf_counter()
    while time.perf_counter() < t_end:
        if work:
            work()
        else:
            time.sleep(step)
        e1, t1 = c.read(), time.perf_counter()
        print(f"{label}\t{t1 - start:7.1f}\t{(e1 - e0) / (t1 - t0):6.1f}", flush=True)
        e0, t0 = e1, t1


start = time.perf_counter()
series("idle", 60)
series("load", 15, work=lambda: tool.run({"pdf": str(scanned.files["pdf"])}))
series("after", 60)
c.close()
