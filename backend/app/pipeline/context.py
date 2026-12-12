"""Contexto del vídeo: ficha de obra y personajes para la visión y la redacción.

Una sola llamada a Gemini por vídeo (metadatos de YouTube + subtítulos + 4
fotogramas) produce una `VideoSheet` con la obra y los personajes probables.
Orden de resolución en `load_or_build_sheet`: ficha manual (`data/context/
<video_id>.json`, plan B) -> caché -> metadatos + Gemini. Todo es best-effort:
si algo falla se devuelve None y el pipeline sigue como sin contexto.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Literal

from pydantic import BaseModel, Field

from .. import paths
from ..clients.gemini import describe_images
from ..config import CONTEXT_MIN_CONFIDENCE, settings
from .vision import _extract_one

log = logging.getLogger("descriu.context")

SHEET_VERSION = 3
DESC_MAX_CHARS = 2000
SUBS_MAX_CHARS = 3000
SUBS_TIMEOUT = 15  # s
SHEET_FRACTIONS = (0.15, 0.40, 0.65, 0.90)
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*$")


class Character(BaseModel):
    name: str
    name_ca: str = ""
    appearance: str = ""
    confidence: float = 0.0
    gender: str = ""  # "m" | "f" | "" (desconocido)
    short_ca: str = ""  # nombre corto habitual («Goku» para «Son Goku»); vacío = igual que name_ca


class VideoSheet(BaseModel):
    work: str = ""
    summary: str = ""
    setting: str = ""
    tone: str = ""
    characters: list[Character] = Field(default_factory=list)
    source: Literal["manual", "auto"] = "auto"


_SHEET_SCHEMA = {
    "type": "object",
    "properties": {
        "work": {"type": "string"}, "summary": {"type": "string"},
        "setting": {"type": "string"}, "tone": {"type": "string"},
        "characters": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "name_ca": {"type": "string"},
                           "appearance": {"type": "string"}, "confidence": {"type": "number"},
                           "gender": {"type": "string", "enum": ["m", "f", "unknown"]},
                           "short_ca": {"type": "string"}},
            "required": ["name", "name_ca", "appearance", "confidence", "gender", "short_ca"]}},
    },
    "required": ["work", "summary", "setting", "tone", "characters"],
}


# --- metadatos -----------------------------------------------------------------

def _http_get(url: str) -> str:
    with urllib.request.urlopen(url, timeout=SUBS_TIMEOUT) as resp:  # noqa: S310
        return resp.read().decode("utf-8", "replace")


def subtitles_to_text(raw: str, ext: str = "vtt") -> str:
    """vtt/json3 -> texto plano sin tiempos, etiquetas ni líneas repetidas."""
    lines: list[str] = []
    if ext == "json3":
        for ev in json.loads(raw).get("events", []):
            lines += "".join(s.get("utf8", "") for s in ev.get("segs", [])).split("\n")
    else:
        for ln in raw.splitlines():
            if "-->" in ln or ln.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
                continue
            lines.append(ln)
    out: list[str] = []
    for ln in lines:
        ln = " ".join(re.sub(r"<[^>]+>", "", ln).split())
        if ln and (not out or ln != out[-1]) and ln not in out[-3:]:
            out.append(ln)
    return " ".join(out)


def _subtitles(info: dict, fetch: Callable[[str], str]) -> str:
    """Texto de los subtítulos en catalán (manuales y, si no, automáticos); "" si no hay o falla."""
    try:
        for key in ("subtitles", "automatic_captions"):
            fmts = (info.get(key) or {}).get("ca") or []
            for ext in ("vtt", "json3"):
                if url := next((f.get("url") for f in fmts if f.get("ext") == ext and f.get("url")), None):
                    return subtitles_to_text(fetch(url), ext)[:SUBS_MAX_CHARS]
    except Exception as exc:  # noqa: BLE001
        log.info("subtítulos no disponibles: %s", exc)
    return ""


def meta_from_info(info: dict, fetch: Callable[[str], str] = _http_get) -> dict[str, Any]:
    """Reduce el `info` de yt-dlp a los campos útiles (y descarga los subtítulos ca)."""
    return {
        "title": info.get("title") or "",
        "description": (info.get("description") or "")[:DESC_MAX_CHARS],
        "channel": info.get("channel") or info.get("uploader") or "",
        "tags": list(info.get("tags") or []),
        "categories": list(info.get("categories") or []),
        "chapters": [{"title": c.get("title", ""), "start_time": c.get("start_time", 0)}
                     for c in info.get("chapters") or []],
        "language": info.get("language") or "",
        "subtitles_text": _subtitles(info, fetch),
    }


def _ytdlp_info(yt_id: str) -> dict:
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(f"https://www.youtube.com/watch?v={yt_id}", download=False)


def fetch_youtube_metadata(yt_id: str) -> dict[str, Any]:
    """Metadatos de un vídeo de YouTube; se guardan en cache_dir/yt/<id>.meta.json y se reutilizan."""
    path = settings.cache_dir / "yt" / f"{yt_id}.meta.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    meta = meta_from_info(_ytdlp_info(yt_id))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    return meta


# --- ficha -----------------------------------------------------------------------

def build_prompt(meta: dict) -> str:
    parts = [
        "You are preparing context for an audio-description system for blind viewers. "
        "Using ONLY the video metadata/subtitles below and the 4 frames (taken at 15%, 40%, 65% and 90% "
        "of the video), identify the work (series, film, show) and its probable characters.",
        "Rules: list a character ONLY if the metadata or subtitles support it (title, description, "
        "tags, dialogue) and nothing in the frames contradicts it; a character named in the metadata "
        "may be listed even if absent from these 4 frames, with their usual look in this work. Never "
        "guess from faces alone. Be honest in "
        "confidence (0-1). If this is not fiction or not a known work, return an empty characters "
        "list and an empty work. Do not invent anything.",
        "For each character give: name (as commonly known), name_ca (the form used in Catalan, "
        "e.g. 'Son Goku'), appearance (short visual description in English that allows recognising "
        "them: hair, clothes, colors), confidence.",
        "Also give for each character: gender ('m' or 'f', only if clearly known; otherwise 'unknown') and short_ca (the short name by which they are normally called in Catalan, e.g. "
        "'Goku' for 'Son Goku'; empty if the same as name_ca).",
        "Also give: summary (one sentence), setting (place/time), tone (e.g. comedic, action).",
        "Metadata (JSON):\n" + json.dumps({k: v for k, v in meta.items() if v}, ensure_ascii=False),
    ]
    return "\n".join(parts)


def build_sheet(meta: dict, frames: list[Path]) -> VideoSheet:
    """Una llamada a Gemini con los metadatos y los fotogramas."""
    raw = describe_images(frames, build_prompt(meta), response_schema=_SHEET_SCHEMA)
    sheet = VideoSheet.model_validate_json(raw)
    # Gemini no admite "" en un enum: "unknown" -> "" (desconocido).
    chars = [c.model_copy(update={"gender": c.gender if c.gender in ("m", "f") else ""})
             for c in sheet.characters]
    return sheet.model_copy(update={"source": "auto", "characters": chars})


def _sheet_frames(video_path: Path, duration: float, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for i, f in enumerate(SHEET_FRACTIONS):
        out = out_dir / f"sheet_{i}.jpg"
        _extract_one(video_path, duration * f, out)
        frames.append(out)
    return frames


def sheet_digest(sheet: VideoSheet | None) -> str | None:
    """Sha corto de la ficha (para invalidar cachés cuando cambia)."""
    if sheet is None:
        return None
    return hashlib.sha256(sheet.model_dump_json().encode()).hexdigest()[:12]


def _manual_sheet(video_id: str) -> VideoSheet | None:
    # Ficha manual del plan B (data/context) o la que escribió el usuario en el estudio (texto libre).
    for path in (settings.context_dir / f"{video_id}.json", paths.studio_dir(video_id) / "sheet.json"):
        if path.is_file():
            return VideoSheet.model_validate_json(path.read_text()).model_copy(update={"source": "manual"})
    return None


def _meta_for(video_id: str) -> dict | None:
    if video_id.startswith("yt-"):
        return fetch_youtube_metadata(video_id[3:])
    info = settings.videos_dir / f"{video_id}.info.json"
    return meta_from_info(json.loads(info.read_text())) if info.is_file() else None


def load_or_build_sheet(video_id: str, video_path: Path, duration: float, *, use_gemini: bool,
                        cache_dir: Path | None = None) -> VideoSheet | None:
    """Ficha manual -> caché -> metadatos + Gemini. Nunca lanza: ante cualquier error, None."""
    try:
        if not _SAFE_ID_RE.match(video_id) or ".." in video_id:
            return None
        if (manual := _manual_sheet(video_id)) is not None:
            return manual
        if not use_gemini:
            return None
        meta = _meta_for(video_id)
        if not meta:
            return None
        key = hashlib.sha256(json.dumps([meta, SHEET_VERSION], sort_keys=True,
                                        ensure_ascii=False).encode()).hexdigest()[:16]
        out = (cache_dir or settings.cache_dir) / video_id
        try:
            cached = json.loads((out / "sheet.json").read_text())
            if cached.get("key") == key:
                return VideoSheet.model_validate(cached["sheet"])
        except (OSError, ValueError, KeyError):
            pass
        sheet = build_sheet(meta, _sheet_frames(Path(video_path), duration, out / "frames"))
        out.mkdir(parents=True, exist_ok=True)
        (out / "sheet.json").write_text(json.dumps({"key": key, "sheet": sheet.model_dump()},
                                                   ensure_ascii=False, indent=2))
        return sheet
    except Exception as exc:  # noqa: BLE001
        log.warning("%s: sin ficha de contexto (%s: %s)", video_id, type(exc).__name__, exc)
        return None


# --- ficha a partir de texto libre (estudio) ---------------------------------------------------

SHEET_TEXT_MAX_CHARS = 2000
USER_CHARACTER_CONFIDENCE = 1.0  # lo que escribe el creador es fiable: entra siempre en los prompts
_LIST_HEAD_RE = re.compile(
    r"(?:personatges?|protagonistes?|actors|reparti(?:ment)?|surten|apareixen|hi ha)\s*(?:principals)?\s*(?:són|son|:)\s*",
    re.IGNORECASE)
_NAME_LINE_RE = re.compile(r"^\s*[-*\u2022]?\s*([A-ZÀ-Ý][\wÀ-ÿ'\u2019·.]*(?:\s+[A-ZÀ-Ý][\wÀ-ÿ'\u2019·.]*){0,3})\s*[:\u2013\u2014-]\s*(.+?)\s*$")
_ITEM_RE = re.compile(r"^\s*((?:[Ee]n|[Nn]a|[Ee]l|[Ll]a|[Ll]['\u2019])\s*(?:[a-zà-ÿ]+\s+)?)?([A-ZÀ-Ý][\wÀ-ÿ'\u2019·.]*(?:\s+[A-ZÀ-Ý][\wÀ-ÿ'\u2019·.]*){0,3})\s*(?:[(:\u2013\u2014-]\s*(.*?)\)?)?\s*$")


def _split_items(chunk: str) -> list[str]:
    """«Pau (el nen), Maria i l'àvia Rosa» -> elementos, sin partir los paréntesis."""
    items, depth, cur = [], 0, ""
    for ch in chunk:
        depth += (ch == "(") - (ch == ")")
        if ch in ",;" and depth <= 0:
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    out: list[str] = []
    for it in items:
        parts = re.split(r"\s+i\s+(?=(?:en |na |el |la |l['\u2019])?[A-ZÀ-Ý])", it) if "(" not in it else [it]
        out += parts
    return [i.strip() for i in out if i.strip()]


def _character(name: str, appearance: str) -> Character:
    return Character(name=name, name_ca=name, appearance=appearance.strip(" .()"),
                     confidence=USER_CHARACTER_CONFIDENCE)


def parse_characters(text: str) -> list[Character]:
    """Personajes que el creador nombra en el texto: «Personatges: Pau (el nen), Maria» o una línea por
    personaje («Pau: el nen de la gorra»). Solo lo que se nombra de forma explícita; nunca se adivina."""
    found: dict[str, Character] = {}
    for line in text.splitlines():
        if (m := _LIST_HEAD_RE.search(line)):
            for item in _split_items(line[m.end():].rstrip(". ")):
                if (im := _ITEM_RE.match(item)):
                    role = re.sub(r"^(?:en|na|el|la|l['\u2019])\s*", "", im.group(1) or "", flags=re.IGNORECASE)
                    found.setdefault(im.group(2).casefold(),
                                     _character(im.group(2), " ".join(x for x in (role.strip(), im.group(3) or "") if x)))
        elif (nm := _NAME_LINE_RE.match(line)):
            found.setdefault(nm.group(1).casefold(), _character(nm.group(1), nm.group(2)))
    return list(found.values())[:12]


def sheet_from_text(text: str) -> VideoSheet | None:
    """Ficha manual a partir de la descripción libre del creador (None si está vacía).

    El texto entero va como resumen (llega a Gemini como contexto) y los personajes nombrados explícitamente
    entran con confianza máxima, así que los usa también la redacción (ALIA) y el corrector de nombres.
    """
    text = text.replace("\r", "").strip()
    if not text:
        return None
    return VideoSheet(summary=" ".join(text.split())[:SHEET_TEXT_MAX_CHARS], characters=parse_characters(text),
                      source="manual")


# --- uso en los prompts ------------------------------------------------------------

def reliable(sheet: VideoSheet | None) -> list[Character]:
    """Personajes con confianza suficiente."""
    if sheet is None:
        return []
    return [c for c in sheet.characters if c.confidence >= CONTEXT_MIN_CONFIDENCE and c.name.strip()]


def vision_hint(sheet: VideoSheet | None) -> str:
    """Bloque de contexto en inglés para Gemini; "" si no hay nada fiable."""
    chars = reliable(sheet)
    manual = sheet is not None and sheet.source == "manual"
    if sheet is None or not (chars or sheet.work.strip() or (manual and sheet.summary.strip())):
        return ""
    lines = ["Video context (written by the video's creator; reliable):" if manual
             else "Video context (from metadata; may be imperfect):"]
    for label, value in (("Work", sheet.work), ("Summary", sheet.summary),
                         ("Setting", sheet.setting), ("Tone", sheet.tone)):
        if value.strip():
            lines.append(f"{label}: {value.strip()}")
    if chars:
        lines.append("Known characters:")
        lines += [f"- {c.name}: {c.appearance.strip()}".rstrip(": ") for c in chars]
    return "\n".join(lines)


def writer_names(sheet: VideoSheet | None) -> list[str]:
    """Nombres en catalán de los personajes fiables (sin repetidos)."""
    seen: list[str] = []
    for c in reliable(sheet):
        n = (c.name_ca or c.name).strip()
        if n not in seen:
            seen.append(n)
    return seen


def _word_in(word: str, blob: str) -> bool:
    return bool(word) and re.search(rf"(?<!\w){re.escape(word.casefold())}(?!\w)", blob) is not None


def introduced_names(sheet: VideoSheet | None, texts: list[str]) -> list[str]:
    """Nombres de la ficha que ya aparecen en los textos de trozos anteriores."""
    blob = " ".join(texts).casefold()
    out: list[str] = []
    for c in reliable(sheet):
        n = (c.name_ca or c.name).strip()
        last = n.split()[-1] if n.split() else ""
        # Cuenta el nombre completo, el corto o la última palabra («Son Goku» -> «en Goku»).
        if n not in out and (n.casefold() in blob or _word_in(c.short_ca.strip(), blob)
                             or (len(last) >= 3 and _word_in(last, blob))):
            out.append(n)
    return out


_ARTICLE = r"(?:(?:en|na|la|el)\s+|l['\u2019])"
_VOWELS = "aeiouàèéíòóúïüh"


def _article(gender: str, form: str) -> str:
    if form[:1].casefold() in _VOWELS:
        return "l'"
    return "en " if gender == "m" else "la "


def fix_names(text: str, sheet: VideoSheet | None, introduced: Iterable[str] = ()) -> str:
    """Artículos coherentes y nombre completo/corto según si el personaje ya se ha presentado.

    Determinista; solo toca las menciones de personajes fiables de la ficha.
    """
    chars = reliable(sheet)
    if not text or not chars or text.startswith("Apareix el text:"):
        return text  # el texto en pantalla se lee literal
    seen = {n.strip().casefold() for n in introduced}
    forms: dict[str, Character] = {}
    for c in chars:
        full = (c.name_ca or c.name).strip()
        for f in (full, c.short_ca.strip(), c.name.strip()):  # también el nombre original («Josep Lopes»)
            if f:
                forms.setdefault(f.casefold(), c)
    alt = "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True))
    rx = re.compile(rf"(?<!\w)(?:(de)\s+)?({_ARTICLE})?({alt})(?!\w)", re.IGNORECASE)

    def sub(m: re.Match) -> str:
        c = forms[m.group(3).casefold()]
        full = (c.name_ca or c.name).strip()
        key = full.casefold()
        form = (c.short_ca.strip() or full) if key in seen else full
        seen.add(key)
        de, art = m.group(1), m.group(2)
        if c.gender in ("m", "f"):
            art_new = _article(c.gender, form)
            if de:
                out = "d'en " if art_new == "en " else f"de {art_new}"
            else:
                out = art_new
            out += form
        else:
            out = (f"{de} " if de else "") + (art or "") + form
        start = m.start()
        before = text[:start].rstrip()
        if not before or before[-1] in ".!?":
            out = out[:1].upper() + out[1:]
        return out

    return rx.sub(sub, text)


def with_introduced(hint: str, names: list[str]) -> str:
    """Añade al hint qué personajes ya se han presentado al oyente."""
    if not hint or not names:
        return hint
    return hint + "\nAlready introduced to the listener: " + ", ".join(names)

