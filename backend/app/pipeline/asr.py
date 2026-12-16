"""Stage 1: Streaming ASR Adapter (Faster-Whisper with NVIDIA CUDA RTX 3050 Ti support)."""

from abc import ABC, abstractmethod
import asyncio
import base64
import io
import logging
import os
from pathlib import Path
import sys
import time
from typing import Tuple
import wave
import numpy as np

logger = logging.getLogger(__name__)


def _register_nvidia_pip_dlls() -> None:
    """
    On Windows, pip-installed nvidia-cublas-cu12 and nvidia-cudnn-cu12 place DLLs
    inside site-packages/nvidia/*/bin. Register them so CTranslate2 finds CUDA 12
    without needing a full system CUDA Toolkit install.
    """
    if sys.platform != "win32":
        return
    for site_dir in sys.path:
        nvidia_root = Path(site_dir) / "nvidia"
        if not nvidia_root.is_dir():
            continue
        for sub in ("cublas", "cudnn"):
            bin_dir = nvidia_root / sub / "bin"
            if bin_dir.is_dir():
                try:
                    os.add_dll_directory(str(bin_dir))
                    os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
                except Exception:
                    pass


class BaseASR(ABC):
    @abstractmethod
    async def transcribe(
        self, audio_f32: np.ndarray, language: str = "en", initial_prompt: str = ""
    ) -> Tuple[str, float]:
        """Returns (source_text, latency_ms)."""


class FasterWhisperASR(BaseASR):
    """Local GPU/CPU Faster-Whisper ASR optimized for low-latency cabin chunks."""

    def __init__(
        self,
        model_size: str = "small.en",
        device: str = "auto",
        compute_type: str = "int8_float16",
    ) -> None:
        self.model_size = model_size
        self.requested_device = device
        self.requested_compute_type = compute_type
        self.active_device = "unloaded"
        self.active_compute_type = "unloaded"
        self._model = None
        self._lock = asyncio.Lock()

    def load_sync(self) -> None:
        if self._model is not None:
            return
        _register_nvidia_pip_dlls()
        from faster_whisper import WhisperModel
        import ctranslate2

        cuda_available = False
        try:
            cuda_available = ctranslate2.get_cuda_device_count() > 0
        except Exception:
            cuda_available = False

        use_cuda = (
            self.requested_device == "cuda"
            or (self.requested_device == "auto" and cuda_available)
        )

        if use_cuda:
            try:
                logger.info(
                    "Loading Faster-Whisper '%s' on CUDA (%s)...",
                    self.model_size,
                    self.requested_compute_type,
                )
                self._model = WhisperModel(
                    self.model_size,
                    device="cuda",
                    compute_type=self.requested_compute_type,
                )
                # Warm up CUDA kernel with 0.5s silence to verify cuBLAS/cuDNN DLLs work
                dummy = np.zeros(8000, dtype=np.float32)
                list(self._model.transcribe(dummy, language="en", beam_size=1)[0])
                self.active_device = "cuda"
                self.active_compute_type = self.requested_compute_type
                logger.info("Faster-Whisper ready on CUDA GPU!")
                return
            except Exception as exc:
                logger.warning("CUDA init failed (%s), falling back to CPU int8.", exc)
                self._model = None

        logger.info("Loading Faster-Whisper '%s' on CPU (int8)...", self.model_size)
        self._model = WhisperModel(
            self.model_size,
            device="cpu",
            compute_type="int8",
        )
        self.active_device = "cpu"
        self.active_compute_type = "int8"
        logger.info("Faster-Whisper ready on CPU (int8).")

    def _transcribe_sync(
        self, audio_f32: np.ndarray, language: str, initial_prompt: str
    ) -> Tuple[str, float]:
        if self._model is None:
            self.load_sync()

        t0 = time.perf_counter()
        # English-only models (.en) force English; multilingual models accept any ISO code or None (auto)
        whisper_lang = "en" if self.model_size.endswith(".en") else (None if language == "auto" else language)

        # Never pass previous transcript as initial_prompt on live streams:
        # Whisper echoes initial_prompt on music/pause chunks causing infinite repeat loops.
        segments, _info = self._model.transcribe(
            audio_f32,
            language=whisper_lang,
            beam_size=1,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=False,
            without_timestamps=True,
            no_speech_threshold=0.88,
            log_prob_threshold=-1.65,
            compression_ratio_threshold=2.6,
            initial_prompt=None,
        )

        valid_parts = []
        max_no_speech = 0.0
        for seg in segments:
            nsp = float(getattr(seg, "no_speech_prob", 0.0))
            max_no_speech = max(max_no_speech, nsp)
            # Only drop truly non-speech hallucinations (preserve quiet/accented YouTube dialogue)
            if nsp > 0.88:
                continue
            if getattr(seg, "avg_logprob", 0.0) < -1.65:
                continue
            if getattr(seg, "compression_ratio", 0.0) > 2.6:
                continue
            cleaned = seg.text.strip()
            if cleaned:
                valid_parts.append(cleaned)

        text = " ".join(valid_parts).strip()
        latency_ms = (time.perf_counter() - t0) * 1000.0

        # Filter known Whisper non-speech hallucinations ONLY when confidence is questionable
        lowered = text.lower().strip(".!?,;:\"'()[] ")
        strict_hallucinations = {
            "thank you for watching",
            "thanks for watching",
            "please subscribe",
            "mbc",
            "subtitles",
            "...",
        }
        soft_hallucinations = {
            "english",
            "thank you",
            "subscribe",
            "you",
            "bye",
            "bye-bye",
            "subtitle",
            "music",
            "applause",
            "silence",
            "uh",
            "um",
        }
        if not lowered or lowered in strict_hallucinations:
            text = ""
        elif lowered in soft_hallucinations and max_no_speech > 0.45:
            text = ""

        return text, latency_ms

    async def transcribe(
        self, audio_f32: np.ndarray, language: str = "en", initial_prompt: str = ""
    ) -> Tuple[str, float]:
        async with self._lock:
            return await asyncio.to_thread(self._transcribe_sync, audio_f32, language, initial_prompt)


class GeminiCloudASR(BaseASR):
    """
    Zero-GPU, ultra-lightweight Cloud ASR using Gemini 3.5 Flash-Lite inline WAV audio.
    Enables 24/7 Cloud CPU deployment (<100MB RAM) using the same GEMINI_API_KEY.
    """

    def __init__(self, api_key: str, model: str = "gemini-3.5-flash-lite") -> None:
        self.api_key = api_key.strip()
        self.model_size = model
        self.active_device = "cloud-api"
        self.active_compute_type = "gemini-audio"
        self._client = None

    def load_sync(self) -> None:
        if self._client is not None or not self.api_key:
            return
        from google import genai

        self._client = genai.Client(api_key=self.api_key)
        logger.info("GeminiCloudASR ready (model=%s, zero-GPU Cloud mode).", self.model_size)

    def _encode_wav_b64(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> str:
        pcm16 = np.clip(audio_f32 * 32767.0, -32768, 32767).astype(np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm16.tobytes())
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def _transcribe_sync(self, audio_f32: np.ndarray, language: str) -> Tuple[str, float]:
        if self._client is None:
            self.load_sync()
        if self._client is None:
            return "", 0.0

        t0 = time.perf_counter()
        wav_b64 = self._encode_wav_b64(audio_f32)
        lang_hint = "" if language == "auto" else f" Language code: {language}."
        interaction = self._client.interactions.create(
            model=self.model_size,
            input=[
                {
                    "type": "text",
                    "text": (
                        "Transcribe the exact spoken words verbatim. Output ONLY the transcript, "
                        "no explanations. If there is only music or silence, output empty string."
                        + lang_hint
                    ),
                },
                {
                    "type": "audio",
                    "data": wav_b64,
                    "mime_type": "audio/wav",
                },
            ],
            generation_config={"temperature": 0.0, "max_output_tokens": 140},
            store=False,
            timeout=10.0,
        )
        text = (interaction.output_text or "").strip().strip('"\' ')
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return text, latency_ms

    async def transcribe(
        self, audio_f32: np.ndarray, language: str = "en", initial_prompt: str = ""
    ) -> Tuple[str, float]:
        return await asyncio.wait_for(
            asyncio.to_thread(self._transcribe_sync, audio_f32, language),
            timeout=11.0,
        )


def create_asr(
    provider: str,
    whisper_model: str,
    whisper_device: str,
    whisper_compute_type: str,
    gemini_api_key: str,
    gemini_transcribe_model: str = "gemini-3.5-transcribe",
) -> BaseASR:
    """Selects Local Faster-Whisper GPU (Laptop) or GeminiCloudASR (24/7 Cloud CPU)."""
    mode = (provider or "auto").strip().lower()
    if mode == "gemini":
        return GeminiCloudASR(api_key=gemini_api_key, model=gemini_transcribe_model)

    if mode == "auto":
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            logger.info("faster_whisper not installed — auto-selecting GeminiCloudASR (Cloud CPU mode).")
            return GeminiCloudASR(api_key=gemini_api_key, model=gemini_transcribe_model)

    return FasterWhisperASR(
        model_size=whisper_model,
        device=whisper_device,
        compute_type=whisper_compute_type,
    )
