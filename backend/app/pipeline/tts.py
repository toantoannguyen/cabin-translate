"""Stage 3: Multi-Voice Natural Neural TTS (Google TTS Fast + Gemini 3.8 Studio TTS + Piper Offline)."""

from abc import ABC, abstractmethod
import asyncio
import base64
import io
import logging
from pathlib import Path
import time
from typing import Dict, Optional, Tuple
import wave

import httpx

logger = logging.getLogger(__name__)


class BaseTTS(ABC):
    @abstractmethod
    async def synthesize(
        self, text: str, voice: str, target_lang: str = "vi", rate: str = "+0%"
    ) -> Tuple[bytes, str, float]:
        """Returns (audio_bytes, audio_mime, latency_ms)."""


class GeminiStudioTTS:
    """
    Studio-quality, warm, natural human voices via Gemini 3.8 Flash-Lite TTS (v1beta).
    Supports Kore (Female), Aoede (Warm Female), Puck (Young Male), Charon (Deep Male)
    across Vietnamese, English, Chinese, Japanese, and Korean.
    """

    def __init__(self, api_key: str, model: str = "gemini-3.8-flash-lite-tts", timeout_sec: float = 6.0) -> None:
        self.model = model
        self.timeout_sec = timeout_sec
        self._client = None
        if api_key and api_key.strip():
            try:
                from google import genai

                self._client = genai.Client(
                    api_key=api_key.strip(),
                    http_options={"api_version": "v1beta"},
                )
            except Exception as exc:
                logger.warning("GeminiStudioTTS init failed: %s", exc)

    @property
    def is_available(self) -> bool:
        return self._client is not None

    def _synth_sync(self, text: str, voice_name: str) -> Tuple[bytes, str, float]:
        if self._client is None:
            raise RuntimeError("GEMINI_API_KEY not configured for Gemini Studio TTS")
        t0 = time.perf_counter()
        interaction = self._client.interactions.create(
            model=self.model,
            input=[
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": text,
                            "annotations": [
                                {
                                    "type": "speech_metadata",
                                    "style": "natural, clear, warm broadcast interpreter speaking smoothly",
                                }
                            ],
                        }
                    ],
                }
            ],
            response_format={"type": "audio"},
            generation_config={"speech_config": [{"voice": voice_name}]},
            store=False,
            timeout=self.timeout_sec,
        )
        if not interaction.output_audio or not interaction.output_audio.data:
            raise RuntimeError("Gemini TTS returned empty audio")
        raw = base64.b64decode(interaction.output_audio.data)
        mime = interaction.output_audio.mime_type or "audio/wav"
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return raw, mime, latency_ms

    async def synthesize(self, text: str, voice_name: str = "Kore") -> Tuple[bytes, str, float]:
        return await asyncio.wait_for(
            asyncio.to_thread(self._synth_sync, text, voice_name),
            timeout=self.timeout_sec + 1.0,
        )


class PiperModelPool:
    """Caches local Piper ONNX Vietnamese models in RAM for ultra-fast offline fallback."""

    def __init__(self, model_paths: Dict[str, str]) -> None:
        self.model_paths = {k: Path(v) for k, v in model_paths.items()}
        self._voices: Dict[str, object] = {}
        self._lock = asyncio.Lock()

    def is_available(self, key: str = "vais1000") -> bool:
        p = self.model_paths.get(key)
        return p is not None and p.is_file()

    def load_sync(self, key: str) -> bool:
        if key in self._voices:
            return True
        path = self.model_paths.get(key)
        if not path or not path.is_file():
            return False
        try:
            from piper_tts import PiperVoice

            logger.info("Loading Piper Local model '%s': %s", key, path.name)
            voice = PiperVoice.load(str(path))
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                voice.synthesize_wav("Xin chào.", wf)
            self._voices[key] = voice
            return True
        except Exception as exc:
            logger.warning("Failed loading Piper model '%s': %s", key, exc)
            return False

    def warmup_all_sync(self) -> list[str]:
        loaded = []
        for key in self.model_paths:
            if self.load_sync(key):
                loaded.append(key)
        return loaded

    def _synth_sync(self, model_key: str, text_vi: str, speaker_id: Optional[int]) -> Tuple[bytes, str, float]:
        if model_key not in self._voices and not self.load_sync(model_key):
            if model_key != "vais1000" and self.load_sync("vais1000"):
                model_key = "vais1000"
                speaker_id = None
            else:
                raise RuntimeError(f"Piper model '{model_key}' unavailable")

        from piper_tts import SynthesisConfig

        voice = self._voices[model_key]
        syn_cfg = SynthesisConfig(speaker_id=speaker_id) if speaker_id is not None else None

        t0 = time.perf_counter()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            if syn_cfg is not None:
                voice.synthesize_wav(text_vi, wf, syn_config=syn_cfg)
            else:
                voice.synthesize_wav(text_vi, wf)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return buf.getvalue(), "audio/wav", latency_ms

    async def synthesize(
        self, model_key: str, text_vi: str, speaker_id: Optional[int] = None
    ) -> Tuple[bytes, str, float]:
        async with self._lock:
            return await asyncio.to_thread(self._synth_sync, model_key, text_vi, speaker_id)


class GoogleFastTTS:
    """Fast, accurate-tone multilingual TTS (~220-320ms, natural Vietnamese pronunciation)."""

    def __init__(self, timeout_sec: float = 3.0) -> None:
        self._http = httpx.AsyncClient(
            timeout=timeout_sec,
            headers={"User-Agent": "Mozilla/5.0"},
        )

    async def synthesize(self, text: str, lang: str = "vi") -> Tuple[bytes, str, float]:
        t0 = time.perf_counter()
        tl = "zh-CN" if lang == "zh" else lang
        chunks_text = _split_short_clauses(text, max_len=160)
        mp3_parts = []
        for part in chunks_text:
            resp = await self._http.get(
                "https://translate.googleapis.com/translate_tts",
                params={"ie": "UTF-8", "client": "tw-ob", "tl": tl, "q": part},
            )
            resp.raise_for_status()
            mp3_parts.append(resp.content)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return b"".join(mp3_parts), "audio/mpeg", latency_ms


class MultiEngineTTS(BaseTTS):
    """
    Routes synthesis across natural studio & fast TTS voices:
      - 'gtts:auto'     -> Google TTS (~250ms, crisp natural Vietnamese & multilingual tones - DEFAULT)
      - 'gemini:Kore'   -> Gemini 3.8 Studio Female (warm, human-like)
      - 'gemini:Aoede'  -> Gemini 3.8 Studio Warm Female
      - 'gemini:Puck'   -> Gemini 3.8 Studio Young Male
      - 'gemini:Charon' -> Gemini 3.8 Studio Deep Male
      - 'piper:...'     -> Local Offline Piper (~60ms backup)
    """

    def __init__(
        self,
        piper_model_path: str,
        piper_vivos_path: str = "",
        piper_25h_path: str = "",
        gemini_api_key: str = "",
        online_timeout_sec: float = 3.0,
    ) -> None:
        self.piper_pool = PiperModelPool(
            {
                "vais1000": piper_model_path,
                "vivos": piper_vivos_path,
                "25hours": piper_25h_path,
            }
        )
        self.gtts = GoogleFastTTS(timeout_sec=online_timeout_sec)
        self.gemini_tts = GeminiStudioTTS(api_key=gemini_api_key, timeout_sec=6.0)
        self._gemini_cooldown_until = 0.0
        self.last_used_voice = "gtts:vi"

    @property
    def piper_ready(self) -> bool:
        return self.piper_pool.is_available("vais1000")

    def warmup_sync(self) -> list[str]:
        return self.piper_pool.warmup_all_sync()

    async def synthesize(
        self,
        text: str,
        voice: str = "gtts:auto",
        target_lang: str = "vi",
        rate: str = "+0%",
    ) -> Tuple[bytes, str, float]:
        clean_text = text.strip()
        if not clean_text:
            return b"", "audio/wav", 0.0

        # 1. Gemini 3.8 Studio Human Voices (works in ALL languages!)
        if voice.startswith("gemini:"):
            voice_name = voice.split(":", 1)[1] or "Kore"
            if self.gemini_tts.is_available and time.perf_counter() >= self._gemini_cooldown_until:
                try:
                    res = await self.gemini_tts.synthesize(clean_text, voice_name=voice_name)
                    self.last_used_voice = f"gemini:{voice_name}"
                    return res
                except Exception as exc:
                    if "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc):
                        self._gemini_cooldown_until = time.perf_counter() + 20.0
                    logger.warning("Gemini Studio TTS failed (%s), falling back to Google TTS.", exc)
            # Graceful fallback to Google Fast TTS
            try:
                res = await self.gtts.synthesize(clean_text, lang=target_lang)
                self.last_used_voice = f"gtts:{target_lang} (fallback)"
                return res
            except Exception:
                if target_lang == "vi" and self.piper_ready:
                    self.last_used_voice = "piper:vais1000 (fallback)"
                    return await self.piper_pool.synthesize("vais1000", clean_text, None)
                raise

        # 2. Google Fast TTS (default crisp tones for VI + all other languages)
        use_google = voice.startswith("gtts:") or voice.startswith("live:") or target_lang != "vi"
        if use_google:
            try:
                res = await self.gtts.synthesize(clean_text, lang=target_lang)
                self.last_used_voice = f"gtts:{target_lang}"
                return res
            except Exception as exc:
                logger.warning("GoogleFastTTS(%s) failed (%s).", target_lang, exc)
                if target_lang == "vi" and self.piper_ready:
                    self.last_used_voice = "piper:vais1000 (fallback)"
                    return await self.piper_pool.synthesize("vais1000", clean_text, None)
                raise

        # 3. Piper Local Offline Vietnamese voices
        parts = voice.split(":")
        model_key = "vais1000"
        speaker_id: Optional[int] = None
        if len(parts) >= 2 and parts[0] == "piper":
            if parts[1] in ("vais1000", "vivos", "25hours"):
                model_key = parts[1]
            if len(parts) >= 3 and parts[2].isdigit():
                speaker_id = int(parts[2])

        self.last_used_voice = voice if voice.startswith("piper:") else "piper:vais1000"
        return await self.piper_pool.synthesize(model_key, clean_text, speaker_id)


def _split_short_clauses(text: str, max_len: int = 160) -> list[str]:
    if len(text) <= max_len:
        return [text]
    words = text.split()
    out, cur = [], []
    cur_len = 0
    for w in words:
        if cur_len + len(w) + 1 > max_len and cur:
            out.append(" ".join(cur))
            cur = [w]
            cur_len = len(w)
        else:
            cur.append(w)
            cur_len += len(w) + 1
    if cur:
        out.append(" ".join(cur))
    return out
