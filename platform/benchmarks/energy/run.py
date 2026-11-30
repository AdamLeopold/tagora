"""E2 · energy per verified result (protocol: PREREG.md in this folder).

Runs one PDF Worker in-process on corpus splits, measures the incremental CPU
package energy of every case (plus GPU board energy with --device gpu), and
scores each output with the same PdfSuite that produced the capability card.

    python benchmarks/energy/run.py --tool tagora-hybrid --splits public hidden --repeats 5

Under WSL2 without Windows interop, start bridge.ps1 on the host once the
script prints that it is waiting.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import platform
import random
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE))

from meters import CpuMeter, GpuMeter, window  # noqa: E402
from tagora.manifest import code_hash, load_manifest  # noqa: E402
from tagora.verify.suites.pdf import PdfSuite  # noqa: E402

TOOLS = HERE.parents[0] / "pdf" / "tools"
WALL_FACTOR = 1.25  # assumption, see PREREG.md
J_PER_WH = 3600.0


def load_tool(tool_dir: Path):
    spec = importlib.util.spec_from_file_location(f"worker_{tool_dir.name.replace('-', '_')}", tool_dir / "tool.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(tool_dir))
    spec.loader.exec_module(mod)
    return mod


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def timed_read(meter) -> tuple[float, float]:
    """Counter value and the midpoint time of the read (bridge reads take ~40 ms)."""
    t0 = time.perf_counter()
    e = meter.read()
    return e, (t0 + time.perf_counter()) / 2


class Meters:
    def __init__(self, device: str):
        self.cpu = CpuMeter()
        self.gpu = GpuMeter() if device == "gpu" else None

    def read(self) -> dict:
        e, t = timed_read(self.cpu)
        out = {"t": t, "cpu": e}
        if self.gpu:
            out["gpu"] = self.gpu.read()
        return out

    def idle(self, seconds: float) -> dict:
        a = self.read()
        time.sleep(seconds)
        b = self.read()
        return diff(a, b)


def diff(a: dict, b: dict) -> dict:
    d = {"s": b["t"] - a["t"], "cpu_J": b["cpu"] - a["cpu"]}
    if "gpu" in a:
        d["gpu_J"] = b["gpu"] - a["gpu"]
    return d


def run_repeat(r: int, cases, tool, suite, m: Meters, args) -> dict:
    order = list(cases)
    random.Random(r).shuffle(order)
    pre = m.idle(args.idle)
    rows = []
    for c in order:
        payload = {"pdf": str(c.files["pdf"])}
        a = m.read()
        out, k = None, 0
        while True:
            o = tool.run(payload)
            out = out or o
            k += 1
            if time.perf_counter() - a["t"] >= args.min_window:
                break
        b = m.read()
        score = suite.score(c, out)
        rows.append({"id": c.id, "scenario": c.scenario, "split": c.split, "pages": c.units, "iters": k,
                     "score": round(score, 4), "passed": score >= suite.pass_threshold, **diff(a, b)})
    post = m.idle(args.idle)
    base = {k: (pre[k] + post[k]) / (pre["s"] + post["s"]) for k in pre if k.endswith("_J")}  # W
    p_pre, p_post = pre["cpu_J"] / pre["s"], post["cpu_J"] / post["s"]
    for row in rows:
        for k, w in base.items():
            row[k.replace("_J", "_incr_J")] = round((row[k] - w * row["s"]) / row["iters"], 3)
        row["s_per_task"] = round(row["s"] / row["iters"], 4)
    drift = abs(p_pre - p_post) / base["cpu_J"]
    return {"repeat": r, "baseline_W": {k.replace("_J", ""): round(w, 2) for k, w in base.items()},
            "baseline_pre_W": round(p_pre, 2), "baseline_post_W": round(p_post, 2),
            "drift": round(drift, 4), "valid": drift <= args.max_drift, "cases": rows}


def sig(x: float, n: int = 5) -> float:
    return float(f"{x:.{n}g}")


def summarize(reps: list[dict], device: str) -> dict:
    keys = ["cpu_incr_J"] + (["gpu_incr_J"] if device == "gpu" else [])

    def task_J(row):
        return sum(row[k] for k in keys)

    per_rep = []
    for rep in reps:
        rows = rep["cases"]
        by = {}
        for scn in sorted({r["scenario"] for r in rows}):
            rs = [r for r in rows if r["scenario"] == scn]
            pages = sum(r["pages"] for r in rs)
            by[scn] = {"J_per_page": sum(task_J(r) for r in rs) / pages,
                       "s_per_page": sum(r["s_per_task"] for r in rs) / pages,
                       "pages": pages, "passed": sum(r["passed"] for r in rs), "n": len(rs)}
        total = sum(task_J(r) for r in rows)
        passed = sum(r["passed"] for r in rows)
        per_rep.append({"by_scenario": by, "J_total": total, "pages": sum(r["pages"] for r in rows),
                        "passed": passed, "n": len(rows), "score_sum": sum(r["score"] for r in rows),
                        "J_per_passed": total / passed if passed else None})

    def stats(vals):
        vals = [v for v in vals if v is not None]
        med = statistics.median(vals)
        mean = statistics.fmean(vals)
        cv = statistics.stdev(vals) / mean if len(vals) > 1 and mean else 0.0
        return {"median": sig(med), "min": sig(min(vals)), "max": sig(max(vals)), "cv": round(cv, 4)}

    scns = per_rep[0]["by_scenario"].keys()
    out = {"repeats": len(per_rep), "by_scenario": {}}
    for s in scns:
        jp = stats([p["by_scenario"][s]["J_per_page"] for p in per_rep])
        out["by_scenario"][s] = {
            "J_per_page": jp,
            "Wh_per_page_package": round(jp["median"] / J_PER_WH, 6),
            "Wh_per_page_wall_est": round(jp["median"] * WALL_FACTOR / J_PER_WH, 6),
            "s_per_page": round(statistics.median(p["by_scenario"][s]["s_per_page"] for p in per_rep), 3),
            "pages": per_rep[0]["by_scenario"][s]["pages"],
            "passed": per_rep[0]["by_scenario"][s]["passed"], "n": per_rep[0]["by_scenario"][s]["n"],
        }
    jpp = stats([p["J_per_passed"] for p in per_rep])
    out["J_per_passed_result"] = jpp
    out["Wh_per_passed_result_wall_est"] = round(jpp["median"] * WALL_FACTOR / J_PER_WH, 6)
    kwh_q = [p["J_total"] * WALL_FACTOR / J_PER_WH / 1000 / p["score_sum"] for p in per_rep]
    out["kWh_per_quality_point_wall_est"] = stats(kwh_q)
    out["pass_rate"] = round(per_rep[0]["passed"] / per_rep[0]["n"], 4)
    out["mean_score"] = round(per_rep[0]["score_sum"] / per_rep[0]["n"], 4)
    if "scanned" in out["by_scenario"]:
        sc = out["by_scenario"]["scanned"]["J_per_page"]
        out["walkthrough_A_2000_scanned_pages_kWh_wall_est"] = {
            k: round(sc[k] * 2000 * WALL_FACTOR / J_PER_WH / 1000, 5) for k in ("median", "min", "max")}
        text = [out["by_scenario"][s]["J_per_page"]["median"] for s in scns if s != "scanned"]
        out["text_page_vs_scanned_max_ratio"] = round(max(text) / sc["median"], 4) if text else None
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tool", default="tagora-hybrid")
    ap.add_argument("--splits", nargs="+", default=["public", "hidden"])
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--idle", type=float, default=30.0)
    ap.add_argument("--min-window", type=float, default=3.0)
    ap.add_argument("--max-drift", type=float, default=0.15)
    ap.add_argument("--max-reruns", type=int, default=2)
    ap.add_argument("--device", default="cpu", choices=["cpu", "gpu"])
    ap.add_argument("--out", default=None)
    ap.add_argument("--resummarize", default=None, help="recompute the summary of a saved result file")
    args = ap.parse_args()

    if args.resummarize:
        p = Path(args.resummarize)
        res = json.loads(p.read_text(encoding="utf-8"))
        dev = res["env"]["device"]
        res["summary"] = summarize(res["repeats"], dev)
        # Sensitivity only: the conclusion uses valid repeats; this shows whether voided ones would change it.
        res["summary_incl_voided"] = summarize(res["repeats"] + res["voided"], dev) if res["voided"] else None
        p.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({k: res[k] for k in ("summary", "summary_incl_voided")}, ensure_ascii=False, indent=1))
        return

    prereg = (HERE / "PREREG.md").read_bytes()
    tool_dir = TOOLS / args.tool
    manifest = load_manifest(tool_dir)
    tool = load_tool(tool_dir)
    suite = PdfSuite()
    cases = []
    for split in args.splits:
        for c in suite.cases(split):
            c.split = split
            cases.append(c)

    gpu_state = None
    try:
        g = GpuMeter()
        gpu_state = {"name": g.name, "power_W": g.power_w(), "util_pct": g.utilization(), "mem_used_MiB": round(g.memory_used_mib())}
    except Exception as e:  # noqa: BLE001
        gpu_state = {"error": str(e)}
    if args.device == "gpu" and (gpu_state.get("util_pct", 100) >= 5 or gpu_state.get("mem_used_MiB", 1e9) >= 2048):
        sys.exit(f"GPU busy, PREREG says wait: {gpu_state}")

    m = Meters(args.device)
    import onnxruntime

    env = {
        "started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prereg_sha256": hashlib.sha256(prereg).hexdigest(),
        "tool": manifest.name, "version": manifest.version, "code_hash": code_hash(manifest),
        "device": args.device, "cpu": cpu_model(), "logical_cpus": __import__("os").cpu_count(),
        "platform": platform.platform(), "python": platform.python_version(),
        "onnxruntime": onnxruntime.__version__, "providers": onnxruntime.get_available_providers(),
        "cpu_meter": m.cpu.source, "gpu_meter": m.gpu.source if m.gpu else None,
        "gpu_state_at_start": gpu_state, "wall_factor_assumed": WALL_FACTOR,
        "args": vars(args), "cases": len(cases), "splits": args.splits,
    }
    print(json.dumps(env, ensure_ascii=False), flush=True)

    # Warm-up (model load, caches) is not measured.
    warm = next((c for c in cases if c.scenario == "scanned"), cases[0])
    tool.run({"pdf": str(warm.files["pdf"])})

    reps, voided = [], []
    r = 0
    while len(reps) < args.repeats:
        rep = run_repeat(r, cases, tool, suite, m, args)
        r += 1
        line = {k: rep[k] for k in ("repeat", "baseline_pre_W", "baseline_post_W", "drift", "valid")}
        print(json.dumps(line), flush=True)
        if rep["valid"]:
            reps.append(rep)
        else:
            voided.append(rep)
            if len(voided) > args.max_reruns:
                print("too many voided repeats; stopping", flush=True)
                break
    m.cpu.close()

    result = {"env": env, "summary": summarize(reps, args.device) if reps else None,
              "summary_incl_voided": summarize(reps + voided, args.device) if voided and reps else None,
              "repeats": reps, "voided": voided,
              "finished": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    out = Path(args.out) if args.out else HERE / "results" / f"{args.tool}-{args.device}-{datetime.now():%Y%m%d-%H%M}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=1))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
