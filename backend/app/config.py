"""Configuración de Descriu: lee las claves y parámetros del entorno (.env).

Las claves NUNCA se escriben en código ni se envían al navegador. Este módulo
es el único sitio donde se leen; el resto del backend importa `settings`.

Nombres de variables aceptados para la clave de AINA: `AINA_API_KEY` o, si no
existe, `HELMCODE_API_KEY` (el nombre de la guía oficial del hackathon).
Para el modelo de visión: `GEMINI_VISION_MODEL` o `GEMINI_MODEL`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Raíz del repositorio: backend/app/config.py -> ../../
ROOT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(ROOT_DIR / ".env")


def _env(*names: str, default: str = "") -> str:
    """Devuelve el primer valor no vacío entre varias variables de entorno."""
    for name in names:
        value = os.getenv(name)
        if value:
            return value.strip()
    return default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value else default


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value else default


# --- Constantes del pipeline (las ajustan T6, T11 y T17) -------------------

# Matxa, voz 2 a speed 1.0: 96 palabras / 34,69 s; ver docs/latencias.md.
WORDS_PER_SECOND: float = 2.77
# Duración mínima de un hueco sin voz para describirlo (T17 la calibra). Con ENGINE_V4 es MIN_GAP_V4_SECONDS:
# lee siempre `min_gap()` en tiempo de ejecución.
MIN_GAP_SECONDS: float = 2.0
MIN_GAP_V4_SECONDS: float = 1.2
# Umbrales de decisión de T11 (hueco corto / largo, en segundos).
DECIDE_SHORT_GAP_SECONDS: float = 4.0
DECIDE_LONG_GAP_SECONDS: float = 10.0
# Confianza a partir de la cual se da por buena una respuesta de CatDecide;
# T17 la calibra (el `decided` propio de CatDecide es demasiado estricto).
DECIDE_MIN_CONFIDENCE: float = 0.8
# Umbral propio de pausa: su confianza cae en ~0.6-0.7; T17 lo calibra.
DECIDE_PAUSE_MIN_CONFIDENCE: float = 0.6
# Confianza mínima de CatDecide para decir una descripción normal (no clave ni apertura):
# segmentos no clave con confianza menor no se dicen.
SAY_MIN_CONFIDENCE: float = 0.85
# Quién decide si se dice una descripción de evento (experimento):
#   "both"   importancia de Gemini + densidad para elegir, CatDecide con SAY_MIN_CONFIDENCE para filtrar;
#   "gemini" solo Gemini: lo que el planificador elige (importancia, tipo, densidad) se dice, sin CatDecide;
#   "cat"    (por defecto, decisión de Joan) solo CatDecide: el planificador no filtra por importancia (solo ordena) y CatDecide dice sí/no con
#            confianza >= CAT_MIN_CONFIDENCE, sin la regla de importancia ni la cobertura forzada.
DECIDE_MODE: str = _env("DECIDE_MODE", default="cat").lower()
CAT_MIN_CONFIDENCE: float = float(_env("CAT_MIN_CONFIDENCE", default="0.75"))
# Descripción inicial: un hueco que empieza antes de OPENING_MERGE_SECONDS se convierte en la
# apertura; si no, se inserta una apertura de OPENING_SPAN_SECONDS en t=0.
OPENING_MERGE_SECONDS: float = 1.0
OPENING_SPAN_SECONDS: float = 0.5
OPENING_MAX_WORDS: int = 20
OPENING_MAX_PEOPLE_WORDS: int = 11  # presupuesto de la frase de personas de la apertura determinista
OPENING_CROWD: int = 10  # más personas que esto: «Molta gent»
OPENING_MIN_WORDS: int = 6  # la apertura dice lugar + personas: mínimo de palabras
OPENING_DUPLICATE_OVERLAP: float = 0.7  # frases de la apertura que se consideran repetidas
OPENING_MIN_SCENE_WORDS: int = 4  # menos que esto: solo se locuta el texto en pantalla
# Los fotogramas de la apertura se toman de los primeros segundos del primer plano.
OPENING_FRAME_WINDOW_SECONDS: float = 3.0
# Mirada atrás: ventana máxima antes del hueco y graella de fotogramas (GRID_COLUMNS columnas).
LOOKBACK_MAX_SECONDS: float = 20.0
GRID_FRAMES: int = 9
GRID_COLUMNS: int = 3
GRID_TILE_WIDTH: int = 320
GRID_DEDUPE_SECONDS: float = 0.4
# Memoria por vídeo: personajes (etiquetas en catalán) y etiquetas de personas ya vistas.
CAST_MAX: int = 6
SEEN_PEOPLE_MAX: int = 30
CAST_MAX_TOKENS: int = 160
# Diálogo con tiempos: Whisper por tramo de voz (perezoso, solo donde miran las ventanas).
DIALOGUE_CONTEXT: bool = True
DIALOGUE_MERGE_SECONDS: float = 0.5  # tramos de voz más cerca que esto se unen
DIALOGUE_MAX_REGION_SECONDS: float = 25.0  # tramos más largos se parten
DIALOGUE_MIN_REGION_SECONDS: float = 0.3  # tramos más cortos no se transcriben
DIALOGUE_PRELOOK_SECONDS: float = 5.0  # el diálogo se mira esto antes de look_from
DIALOGUE_MAX_WORDS: int = 60  # palabras de diálogo que se pasan a cada hueco (las últimas)
# Verificación de la frase escrita contra la descripción visual (CatDecide sí/no).
FACTCHECK_MIN_CONFIDENCE: float = 0.7
# Nombres de personajes: evidencia mínima consistente y confianza mínima de cada observación.
NAMES_ENABLED: bool = False  # opt-in: extrae nombres del diálogo y los lía a personajes
NAME_MAX_ATTEMPTS: int = 3  # respuestas «none» tras las que se deja de intentar un nombre
NAME_MIN_EVIDENCE: int = 2
NAME_BIND_MIN_CONFIDENCE: float = 0.6
NAME_BIND_FRAME_FRACTIONS: tuple[float, ...] = (1 / 3, 2 / 3)
NAME_EXTRACT_MAX_TOKENS: int = 300
NAME_LINES_MAX: int = 300  # líneas ya procesadas que se recuerdan
# Pausa solo si el audio no cabe en el hueco, la importancia es máxima y no ha habido otra
# pausa en los últimos PAUSE_MIN_INTERVAL_SECONDS (segundos de vídeo).
PAUSE_MIN_INTERVAL_SECONDS: float = 45.0
# Motor de dos listas: "events" (eventos visuales + huecos, ver pipeline/scheduler_ad.py) o
# "gaps" (una visión por hueco, el camino anterior).
ENGINE_MODE: str = _env("ENGINE_MODE", default="events")
EVENT_WINDOW_SECONDS: float = 30.0  # tramo de vídeo que cubre cada llamada de eventos a Gemini
EVENTS_PER_WINDOW: int = 6  # máximo de eventos por ventana
EVENT_GRID_FRAMES: int = 12  # fotogramas (graella) por ventana
EVENT_GRID_COLUMNS: int = 4
# Entrada de visión del motor de eventos: "video" (clip de la ventana) o "grid" (graella de fotogramas).
VISION_INPUT: str = _env("VISION_INPUT", default="video")
EVENTS_VIDEO_HEIGHT: int = 360  # alto del clip enviado a Gemini
EVENTS_VIDEO_CRF: int = 30
EVENTS_VIDEO_MAX_MB: float = 8.0  # clip mayor que esto: esa ventana vuelve a la graella
EVENTS_TEXT_CHECK_WIDTH: int = 960  # ancho del fotograma con el que se confirma un texto en pantalla
# Rótulos de cadena/marca de agua que nunca cuentan como texto en pantalla (normalizados: a-z0-9).
EVENTS_IGNORED_TEXTS: frozenset[str] = frozenset({"3cat", "super3", "super", "tv3", "3catinfo", "clan", "324"})
EVENT_MAX_AGE: float = 25.0  # un evento más antiguo que esto (respecto al hueco) caduca
EVENT_LOW_SLOT_SECONDS: float = 4.0  # un evento de importancia 1 solo entra en huecos de al menos esto
EVENT_COMBINE_MIN_WORDS: int = 16  # presupuesto de palabras mínimo para unir dos eventos en una frase
EVENT_COMBINE_MIN_IMPORTANCE: int = 2
EVENT_PENDING_MAX: int = 12  # eventos sin decir que pasan al trozo siguiente
# Pasada de historia (pipeline/story.py): una llamada a Gemini con todo el vídeo (o por bloques si es largo)
# que da resumen, ambientación y momentos clave. Los momentos clave tienen prioridad en el planificador.
STORY_ENABLED: bool = _env("STORY_ENABLED", default="1").lower() in ("1", "true", "yes")
STORY_MAX_SECONDS: float = 180.0  # hasta esta duración, una sola llamada con el vídeo entero
STORY_BLOCK_SECONDS: float = 120.0  # más largo: bloques de ~esta duración, pasando el resumen del anterior
STORY_VIDEO_MAX_MB: float = 15.0  # límite del clip (en línea) de un bloque de historia
STORY_KEY_MOMENTS_MAX: int = 6
STORY_KEY_IMPORTANCE: int = 3
KEY_DEDUPE_SECONDS: float = 3.0  # un evento de ventana a esta distancia de un momento clave se descarta
STORY_RUNS: int = _env_int("STORY_RUNS", 2)  # llamadas de historia en paralelo; se quedan los momentos que salen en todas (1 = una)
STORY_MATCH_SECONDS: float = 4.0  # dos momentos de llamadas distintas son el mismo si distan menos de esto
# Gemini determinista en lo posible (historia, eventos y visión): temperatura mínima.
GEMINI_TEMPERATURE: float = 0.0
# Camino de los momentos clave: "simple" (la historia ya da la frase en catalán: solo limpieza mecánica,
# sin etiquetas del reparto, sin unir momentos, sin bucle de fact check) o "full" (el camino largo anterior).
KEY_PATH: str = _env("KEY_PATH", default="simple").lower()
KEY_MERGE_SECONDS: float = 10.0  # un momento «start» con otro posterior a menos de esto se funde en él
KEY_OPENING_SECONDS: float = 3.0  # un momento clave tan al principio ya lo cubre la apertura
# Una pausa por momento clave solo exige este intervalo desde cualquier otra pausa (el normal es PAUSE_MIN_INTERVAL_SECONDS).
PAUSE_KEY_INTERVAL_SECONDS: float = 20.0
# Pausa de un momento clave sin hueco: primer corte de frase (silencio >= KEY_BREAK_MIN_SILENCE) dentro de
# KEY_PAUSE_SEARCH_SECONDS tras t; si no hay, justo en t. Un momento clave caduca antes que un evento normal.
KEY_BREAK_MIN_SILENCE: float = 0.25
KEY_PAUSE_SEARCH_SECONDS: float = 6.0
KEY_MAX_AGE_SECONDS: float = 10.0
KEY_MIN_SLOT_SECONDS: float = 4.0  # un momento clave no cabe en un hueco más corto: pide pausa (y se une al vecino)
KEY_PAUSE_COMBINED_WORDS: int = 24  # presupuesto de una pausa que une dos momentos clave
# Volumen del vídeo durante una descripción en modo "duck" (lo aplica el reproductor).
DUCK_VOLUME: float = 0.25
# Presupuesto de palabras en modo pausa (el vídeo está parado) y tokens máximos de T12.
PAUSE_MAX_WORDS: int = 15
WRITE_MAX_TOKENS: int = 120
# Letras mínimas para que el texto en pantalla de T10 cuente (descarta fragmentos).
MIN_ON_SCREEN_LETTERS: int = 3
WRITE_WORD_MARGIN: int = 2
WRITE_MAX_SHORTEN_TRIES: int = 2
# Speed base de Matxa con el que se sintetiza primero, y mínimo al acelerar (T13).
TTS_BASE_SPEED: float = 1.4
# Speed máximo de Matxa antes de acortar el texto (T13).
TTS_MAX_SPEED: float = 1.5
# Paso de redondeo del speed (hacia arriba) y recorte de silencios del WAV.
TTS_SPEED_STEP: float = 0.05
TTS_SILENCE_DB: float = -40.0
TTS_SILENCE_PAD_MS: int = 50
# Sonoridad objetivo de cada descripción sintetizada (LUFS) y techo de pico (dBFS); entran en la clave de caché.
TTS_TARGET_LUFS: float = -16.0
TTS_TRUE_PEAK_DB: float = -1.5
# Confianza mínima (0-1) de un personaje de la ficha para entrar en los prompts.
CONTEXT_MIN_CONFIDENCE: float = 0.6


# --- Motor v4 «avanzado» (ENGINE_V4): más cerca de la audiodescripción profesional -----------
# Medido en AD profesional: ~3,1 palabras/s, 5-6 AD/min, entra 0,2-1,3 s tras la frase, se rellenan
# casi todos los huecos >= 1,2 s. Con ENGINE_V4=0 el motor es exactamente el de engine-v3.
ENGINE_V4: bool = _env("ENGINE_V4", default="1").lower() in ("1", "true", "yes")
AD_LEAD_IN_SECONDS: float = 0.3  # la AD entra esto después de que acabe la frase
AD_TAIL_MARGIN_SECONDS: float = 0.1  # y acaba esto antes de la frase siguiente
AD_MIN_EFFECTIVE_SECONDS: float = 1.0  # los márgenes nunca dejan el hueco por debajo de esto
AD_WORDS_PER_SECOND: float = 3.0  # presupuesto de redacción (Matxa 2,77 a speed 1.0; el TTS acelera hasta 1.2)
SHORT_SLOT_SECONDS: float = 1.8  # hueco más corto que esto: etiqueta de 2-4 palabras
SHORT_SLOT_MAX_WORDS: int = 4
EVENT_LOW_SLOT_ACTION_SECONDS: float = 2.0  # una acción/reacción de importancia 1 entra en huecos de al menos esto
AD_TARGET_PER_MIN: float = 5.0  # por debajo de esta densidad (AD/min, ventana de 60 s) se relaja la importancia 1
AD_MAX_PER_MIN: float = 8.0  # por encima, solo importancia >= 2 o momentos clave
# Micropausa (v4): en series con mucho diálogo los huecos son de ~1 s y la frase no cabe. Si el audio ya
# redactado (sin reescribirlo: no añade latencia) dura como mucho MICRO_PAUSE_MAX_SECONDS, la importancia
# es >= MICRO_PAUSE_MIN_IMPORTANCE y han pasado MICRO_PAUSE_INTERVAL_SECONDS desde la última pausa, el vídeo
# se para en el hueco mientras se dice, en vez de descartarla.
MICRO_PAUSE_MAX_SECONDS: float = _env_float("MICRO_PAUSE_MAX_SECONDS", 4.5)
MICRO_PAUSE_MIN_IMPORTANCE: int = 2
MICRO_PAUSE_INTERVAL_SECONDS: float = _env_float("MICRO_PAUSE_INTERVAL_SECONDS", 10.0)
COVERAGE_MAX_SILENCE_SECONDS: float = 40.0  # tanto sin AD: CatDecide no veta y la importancia 1 entra
LONG_GAP_SPLIT_SECONDS: float = 8.0  # huecos de al menos esto se parten en subhuecos encadenados
SUBSLOT_MIN_SECONDS: float = 4.0  # >= KEY_MIN_SLOT_SECONDS: un momento clave cabe en un subhueco
CHAIN_BREATH_SECONDS: float = 0.3  # el subhueco siguiente empieza esto después del corte


def min_gap() -> float:
    """Duración mínima de hueco vigente (depende de ENGINE_V4, leído en tiempo de ejecución)."""
    return MIN_GAP_V4_SECONDS if ENGINE_V4 else MIN_GAP_SECONDS


def ad_words_per_second() -> float:
    """Palabras por segundo del presupuesto de redacción (el TTS sigue con WORDS_PER_SECOND)."""
    return AD_WORDS_PER_SECOND if ENGINE_V4 else WORDS_PER_SECOND


def _env_set(name: str) -> frozenset[str]:
    """Lista separada por comas -> conjunto (sin espacios ni entradas vacías)."""
    return frozenset(x.strip() for x in os.getenv(name, "").split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    # AINA (API compatible con OpenAI)
    aina_api_key: str = field(default_factory=lambda: _env("AINA_API_KEY", "HELMCODE_API_KEY"))
    aina_base_url: str = field(
        default_factory=lambda: _env(
            "AINA_BASE_URL", default="https://hackathon-api.applied-intelligence.bsc.es/v1"
        ).rstrip("/")
    )
    aina_llm_model: str = field(default_factory=lambda: _env("AINA_LLM_MODEL", default="alia-40b"))
    aina_decide_model: str = field(default_factory=lambda: _env("AINA_DECIDE_MODEL", default="catdecide-1"))
    aina_tts_model: str = field(default_factory=lambda: _env("AINA_TTS_MODEL", default="matxa-tts-ca"))
    aina_tts_voice: str = field(default_factory=lambda: _env("AINA_TTS_VOICE", default="2"))
    aina_asr_model: str = field(default_factory=lambda: _env("AINA_ASR_MODEL", default="whisper-large-v3-ca"))
    aina_translate_model: str = field(
        default_factory=lambda: _env("AINA_TRANSLATE_MODEL", default="salamandra-ta-7b")
    )
    aina_timeout: float = field(default_factory=lambda: _env_float("AINA_TIMEOUT", 180.0))
    aina_connect_timeout: float = field(default_factory=lambda: _env_float("AINA_CONNECT_TIMEOUT", 10.0))
    aina_max_retries: int = field(default_factory=lambda: _env_int("AINA_MAX_RETRIES", 3))

    # Gemini (visión)
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY"))
    gemini_model: str = field(
        default_factory=lambda: _env("GEMINI_VISION_MODEL", "GEMINI_MODEL", default="gemini-3.8-flash")
    )
    # Latencia de Gemini (v4): razonamiento, resolución de la imagen/vídeo y petición de refuerzo (segundos;
    # 0 = sin refuerzo). Sin ENGINE_V4 los valores por defecto son vacíos/0 (como engine-v3).
    gemini_thinking_level: str = field(
        default_factory=lambda: _env("GEMINI_THINKING_LEVEL", default="low" if ENGINE_V4 else "").lower())
    gemini_media_resolution: str = field(
        default_factory=lambda: _env("GEMINI_MEDIA_RESOLUTION", default="medium" if ENGINE_V4 else "").lower())
    gemini_hedge_seconds: float = field(
        default_factory=lambda: _env_float("GEMINI_HEDGE_SECONDS", 20.0 if ENGINE_V4 else 0.0))

    # App
    host: str = field(default_factory=lambda: _env("HOST", default="0.0.0.0"))
    port: int = field(default_factory=lambda: _env_int("PORT", 8000))
    max_concurrency: int = field(default_factory=lambda: _env_int("MAX_CONCURRENCY", 4))
    videos_dir: Path = field(default_factory=lambda: ROOT_DIR / _env("VIDEOS_DIR", default="data/videos"))
    cache_dir: Path = field(default_factory=lambda: ROOT_DIR / _env("CACHE_DIR", default="data/cache"))
    # Fichas de contexto manuales (plan B): data/context/<video_id>.json
    context_dir: Path = field(default_factory=lambda: ROOT_DIR / _env("CONTEXT_DIR", default="data/context"))
    frontend_dir: Path = ROOT_DIR / "frontend"

    # Streaming (fase 2): vacío = ningún vídeo de YouTube permitido
    yt_allowlist: frozenset[str] = field(default_factory=lambda: _env_set("YT_ALLOWLIST"))
    yt_max_seconds: float = field(default_factory=lambda: _env_float("YT_MAX_SECONDS", 600.0))
    # Duración de cada trozo que se procesa por adelantado y segundos de colchón objetivo.
    chunk_seconds: float = field(default_factory=lambda: _env_float("CHUNK_SECONDS", 30.0))
    buffer_target: float = field(default_factory=lambda: _env_float("BUFFER_TARGET", 60.0))
    # Trozos que se procesan a la vez por vídeo (el planificador de streaming).
    stream_workers: int = field(default_factory=lambda: _env_int("STREAM_WORKERS", 2))
    # Pasos totalmente simulados en el streaming (sin red ni claves): STREAM_OFFLINE=1.
    stream_offline: bool = field(
        default_factory=lambda: _env("STREAM_OFFLINE").lower() in ("1", "true", "yes"))
    # Whisper del vídeo entero como contexto de la visión: bloquea el arranque (20-100 s
    # medidos), así que en streaming está desactivado salvo STREAM_TRANSCRIBE=1.
    stream_transcribe: bool = field(
        default_factory=lambda: _env("STREAM_TRANSCRIBE").lower() in ("1", "true", "yes"))

    # Estudio de creadores (subida de vídeos propios): límites de tamaño y duración.
    upload_max_mb: float = field(default_factory=lambda: _env_float("UPLOAD_MAX_MB", 500.0))
    upload_max_seconds: float = field(default_factory=lambda: _env_float("UPLOAD_MAX_SECONDS", 900.0))

    @property
    def upload_max_bytes(self) -> int:
        return int(self.upload_max_mb * 1024 * 1024)

    @property
    def has_aina_key(self) -> bool:
        return bool(self.aina_api_key)

    @property
    def has_gemini_key(self) -> bool:
        return bool(self.gemini_api_key)


settings = Settings()
