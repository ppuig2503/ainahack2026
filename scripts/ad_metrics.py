"""Métricas de AD de una caché de streaming (cache/<vid>/chunks/*.json + prepared.json), comparables con el
análisis profesional: AD/min, palabras/s, entrada tras el diálogo, solape con voz, huecos >=1,2 s rellenados,
latencia por trozo.

    .venv/bin/python scripts/ad_metrics.py <cache_dir> <video_id> [...]
"""
import json
import statistics as st
import sys
import wave
from pathlib import Path


def wav_seconds(p: Path) -> float | None:
    try:
        with wave.open(str(p)) as w:
            return w.getnframes() / w.getframerate()
    except Exception:
        return None


def metrics(cache: Path, vid: str) -> dict:
    d = cache / vid
    prep = json.loads((d / "prepared.json").read_text())
    speech = sorted(tuple(x) for x in prep["speech"])
    dur = prep["duration"]
    segs, walls = [], []
    for f in sorted((d / "chunks").glob("*.json"), key=lambda p: int(p.stem)):
        c = json.loads(f.read_text())
        segs += [s for s in c["segments"] if s.get("kind", "ad") == "ad"]
        if c.get("timings", {}).get("wall"):
            walls.append(c["timings"]["wall"])
    segs.sort(key=lambda s: s["start"])
    rows = []
    for s in segs:
        text = s["text"]["ca"]
        name = s["audio_url"].rsplit("/", 1)[-1]
        secs = wav_seconds(d / name) or (s["end"] - s["start"])
        start, end = s["start"], s["start"] + secs
        pause = s.get("mode") == "pause"
        prev_end = max([e for a, e in speech if e <= start + 1e-6], default=None)
        overlap = 0.0 if pause else sum(max(0.0, min(end, b) - max(start, a)) for a, b in speech)
        rows.append(dict(start=start, secs=secs, words=len(text.split()), mode=s.get("mode"), text=text,
                         lead=None if prev_end is None else start - prev_end, overlap=overlap))
    # huecos brutos >= 1,2 s
    bounds, cur = [], 0.0
    for a, b in speech + [(dur, dur)]:
        if a - cur >= 1.2:
            bounds.append((cur, a))
        cur = max(cur, b)
    filled = sum(any(g0 - 0.05 <= r["start"] < g1 for r in rows if r["mode"] != "pause") for g0, g1 in bounds)
    content = [r for r in rows if r["start"] > 0.5]  # sin la apertura
    leads = [r["lead"] for r in content if r["lead"] is not None and r["mode"] != "pause"]
    ducks = [r for r in rows if r["mode"] != "pause"]
    return dict(
        video=vid, duration=round(dur, 1), n_ad=len(rows), n_pause=sum(r["mode"] == "pause" for r in rows),
        ad_per_min=round(len(rows) / dur * 60, 2),
        wps=round(sum(r["words"] for r in rows) / max(1e-6, sum(r["secs"] for r in rows)), 2),
        words_median=st.median([r["words"] for r in rows]) if rows else 0,
        secs_median=round(st.median([r["secs"] for r in rows]), 2) if rows else 0,
        pct_narrated=round(100 * sum(r["secs"] for r in ducks) / dur, 1),
        pct_dialogue=round(100 * sum(b - a for a, b in speech) / dur, 1),
        gaps_filled=f"{filled}/{len(bounds)}",
        lead_median=round(st.median(leads), 2) if leads else None,
        overlap_total_s=round(sum(r["overlap"] for r in rows), 2),
        n_overlapping=sum(r["overlap"] > 0.15 for r in rows),
        chunk_wall_median=round(st.median(walls), 1) if walls else None,
        chunk_wall_max=round(max(walls), 1) if walls else None,
        rows=rows,
    )


if __name__ == "__main__":
    cache = Path(sys.argv[1])
    for vid in sys.argv[2:]:
        m = metrics(cache, vid)
        rows = m.pop("rows")
        print(json.dumps(m, ensure_ascii=False))
        if "-v" in sys.argv[0:1] or True:
            for r in rows:
                print(f"  {r['start']:7.2f} {r['secs']:4.1f}s {r['mode']:5} lead={r['lead'] if r['lead'] is None else round(r['lead'],2)} ov={r['overlap']:.2f} | {r['text']}")
