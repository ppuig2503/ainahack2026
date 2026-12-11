"""T16: procesa los vídeos de demo con las APIs reales y mide latencias por paso."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app import cache
from backend.app.config import settings
from backend.app.pipeline.orchestrator import process

VIDEOS = ("merli", "pa_negre", "plats_bruts")
VIDEO_DIR = ROOT / "data" / "videos"
DOC = ROOT / "docs" / "latencias.md"
SECTION_TITLE = "## Pipeline completo (T16)"
STEPS = ("ingest", "gaps", "transcribe", "vision", "decide", "write", "speak")
SINGLE_STEPS = ("ingest", "gaps", "transcribe")
MAX_TOTAL_S = 90.0
MAX_CACHE_S = 1.0


def step_rows(timings: dict) -> list[tuple[str, float, float | None]]:
    """(paso, suma en s, máximo de un solo hueco o None si es un valor único)."""
    gaps = timings.get("gaps", [])
    rows = []
    for step in STEPS:
        total = float(timings.get("steps", {}).get(step, 0.0))
        if step in SINGLE_STEPS:
            rows.append((step, total, None))
        else:
            rows.append((step, total, max((float(g.get(step, 0.0)) for g in gaps), default=0.0)))
    return rows


def slowest_step(timings: dict) -> str:
    """Paso con mayor coste serial: el máximo por hueco, o el valor si es único."""
    rows = step_rows(timings)
    return max(rows, key=lambda r: r[2] if r[2] is not None else r[1])[0]


def verdict(total: float, cache_s: float) -> bool:
    return total <= MAX_TOTAL_S and cache_s < MAX_CACHE_S


def advice(timings: dict, total: float, max_concurrency: int) -> str:
    if total <= MAX_TOTAL_S:
        return ""
    return (f"> {MAX_TOTAL_S:.0f} s: paso más costoso `{slowest_step(timings)}`; "
            f"MAX_CONCURRENCY actual {max_concurrency}, probar subirlo.")


def _fmt(x: float | None) -> str:
    return "-" if x is None else f"{x:.2f}"


def video_markdown(name: str, result: dict) -> str:
    t = result["timings"]
    ok = verdict(result["wall"], result["cache_s"])
    lines = [f"### {name}", "",
             "| Paso | Suma (s) | Máx. por hueco (s) |", "|---|---:|---:|"]
    lines += [f"| {s} | {_fmt(total)} | {_fmt(mx)} |" for s, total, mx in step_rows(t)]
    lines += ["", f"- Total (pared): {result['wall']:.2f} s "
                  f"{'✅' if result['wall'] <= MAX_TOTAL_S else '❌'} (límite {MAX_TOTAL_S:.0f} s)",
              f"- Huecos: {t.get('n_gaps', 0)}; segmentos: {t.get('n_segments', 0)}",
              f"- Caché: {result['cache_s']:.3f} s "
              f"{'✅' if result['cache_s'] < MAX_CACHE_S else '❌'} (límite {MAX_CACHE_S:.0f} s)",
              f"- Resultado: {'✅' if ok else '❌'}"]
    return "\n".join(lines)


def section_markdown(results: dict[str, dict], today: str, max_concurrency: int) -> str:
    parts = [SECTION_TITLE, "",
             f"Medición del {today} con las APIs reales. MAX_CONCURRENCY = {max_concurrency}.", ""]
    for name, res in results.items():
        if "error" in res:
            parts += [f"### {name}", "", f"❌ Error: {res['error']}", ""]
        else:
            parts += [video_markdown(name, res), ""]
            hint = advice(res["timings"], res["wall"], max_concurrency)
            if hint:
                parts += [hint, ""]
    parts += ["Nota: la suma de tiempos por paso supera el tiempo de pared porque los huecos "
              "se procesan en paralelo (hasta MAX_CONCURRENCY a la vez); `decide` se ejecuta "
              "en secuencia, hueco a hueco, porque depende de la descripción previa.", ""]
    return "\n".join(parts)


def replace_section(doc: str, section: str) -> str:
    """Reemplaza la sección T16 hasta el siguiente `## `, o la añade al final."""
    pattern = re.compile(rf"^{re.escape(SECTION_TITLE)}\n.*?(?=^## |\Z)", re.S | re.M)
    block = section.rstrip("\n") + "\n\n"
    if pattern.search(doc):
        return pattern.sub(lambda _: block, doc, count=1).rstrip("\n") + "\n"
    return doc.rstrip("\n") + "\n\n" + block.rstrip("\n") + "\n"


async def _measure(video: Path) -> dict:
    t0 = time.perf_counter()
    manifest = await process(video, force=True)
    wall = time.perf_counter() - t0
    meta = json.loads((cache.video_dir(manifest.video_id) / "meta.json").read_text())
    t1 = time.perf_counter()
    await process(video, force=False)
    cache_s = time.perf_counter() - t1
    return {"wall": wall, "cache_s": cache_s, "timings": meta["timings"],
            "segments": [(s.start, s.end, s.mode, s.text.get("ca", "")) for s in manifest.segments]}


def _print_result(name: str, res: dict) -> None:
    print(f"\n== {name} ==")
    if "error" in res:
        print(f"ERROR: {res['error']}")
        return
    print(video_markdown(name, res).split("\n", 2)[2])
    hint = advice(res["timings"], res["wall"], settings.max_concurrency)
    if hint:
        print(hint)
    for start, end, mode, text in res["segments"]:
        print(f"  [{start:.1f}-{end:.1f}] {mode}: {text}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--videos", nargs="+", default=list(VIDEOS))
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--no-write-doc", action="store_true")
    args = p.parse_args()

    results: dict[str, dict] = {}
    for name in args.videos:
        name = Path(name).stem
        for run in range(args.runs):
            label = name if args.runs == 1 else f"{name} (run {run + 1})"
            try:
                results[label] = asyncio.run(_measure(VIDEO_DIR / f"{name}.mp4"))
            except Exception as exc:  # noqa: BLE001 - seguimos con el resto de vídeos
                results[label] = {"error": f"{type(exc).__name__}: {exc}"}
            _print_result(label, results[label])

    if not args.no_write_doc:
        section = section_markdown(results, date.today().isoformat(), settings.max_concurrency)
        DOC.write_text(replace_section(DOC.read_text(), section))
        print(f"\nActualizado {DOC}")
    return 1 if any("error" in r or not verdict(r["wall"], r["cache_s"]) for r in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
