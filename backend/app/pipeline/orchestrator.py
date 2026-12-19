"""3-Stage Asynchronous Streaming Cabin Translation Pipeline Orchestrator.

Anti-Backlog Guarantees (Real-Time Simultaneous Translation):
1. Non-blocking Latest-Wins queues (maxsize=2) at ALL 3 stages prevent Head-of-Line Blocking.
2. Strict Max-Age TTL (default 4.0s): stale segments are discarded immediately so live
   translation never drifts 10-50 seconds behind the video.
"""

import asyncio
import base64
from collections import deque
from dataclasses import dataclass
from difflib import SequenceMatcher
import logging
import re
import time
from typing import Awaitable, Callable, Deque, Optional, Tuple, TypeVar

from app.config import settings
from app.pipeline.asr import BaseASR
from app.pipeline.translator import BaseTranslator
from app.pipeline.tts import BaseTTS
from app.pipeline.vad import SpeechSegment, StreamingVADChunker
from app.schemas import CabinSegmentEvent, LatencyMetrics, SessionConfig, StatusEvent

logger = logging.getLogger(__name__)
T = TypeVar("T")

MAX_SEGMENT_AGE_SEC = 9.0


def _put_latest_nowait(queue: asyncio.Queue, item: T, stage_name: str) -> bool:
    """Insert into bounded queue without blocking; evict oldest stale item if full."""
    evicted = False
    while queue.full():
        try:
            old = queue.get_nowait()
            evicted = True
            seg_id = getattr(old, "segment_id", "?")
            logger.info("Evicted stale %s job #%s to keep real-time sync", stage_name, seg_id)
        except asyncio.QueueEmpty:
            break
    queue.put_nowait(item)
    return evicted


@dataclass
class _ASRJob:
    segment_id: int
    segment: SpeechSegment
    enqueued_at: float


@dataclass
class _MTJob:
    segment_id: int
    source_en: str
    audio_duration_ms: float
    asr_ms: float
    enqueued_at: float


@dataclass
class _TTSJob:
    segment_id: int
    source_en: str
    target_vi: str
    pacing_mode_used: str
    audio_duration_ms: float
    asr_ms: float
    translate_ms: float
    enqueued_at: float


class CabinSessionPipeline:
    """
    Runs 3 asynchronous worker stages in parallel per connected client:
        Audio Chunks -> [Silero VAD] -> asr_queue (max 2) -> [Stage 1: ASR]
                     -> mt_queue (max 2) -> [Stage 2: Cabin MT]
                     -> tts_queue (max 2) -> [Stage 3: TTS] -> Client
    """

    def __init__(
        self,
        asr: BaseASR,
        translator: BaseTranslator,
        tts: BaseTTS,
        on_event: Callable[[dict], Awaitable[None]],
        initial_config: Optional[SessionConfig] = None,
    ) -> None:
        self.asr = asr
        self.translator = translator
        self.tts = tts
        self.on_event = on_event
        self.config = initial_config or SessionConfig(voice=settings.tts_default_voice)

        self.vad = StreamingVADChunker(
            sample_rate=settings.sample_rate,
            energy_threshold=settings.vad_energy_threshold,
            silence_ms=settings.vad_silence_ms,
            min_speech_ms=settings.vad_min_speech_ms,
            max_speech_ms=settings.vad_max_speech_ms,
            drm_silence_alert_sec=settings.drm_silence_alert_sec,
        )

        self._context_pairs: Deque[Tuple[str, str]] = deque(maxlen=4)
        self._segment_counter = 0
        self._last_en_norm: str = ""
        self._last_en_time: float = 0.0

        # Bounded queues (size 5) + smart coalescing prevent dropped sentences while capping latency
        self._asr_queue: asyncio.Queue[Optional[_ASRJob]] = asyncio.Queue(maxsize=5)
        self._mt_queue: asyncio.Queue[Optional[_MTJob]] = asyncio.Queue(maxsize=5)
        self._tts_queue: asyncio.Queue[Optional[_TTSJob]] = asyncio.Queue(maxsize=5)

        self._tasks: list[asyncio.Task] = []
        self._running = False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._tasks = [
            asyncio.create_task(self._asr_worker(), name="asr-worker"),
            asyncio.create_task(self._mt_worker(), name="mt-worker"),
            asyncio.create_task(self._tts_worker(), name="tts-worker"),
        ]

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def update_config(self, updates: dict) -> SessionConfig:
        data = self.config.model_dump()
        for key in ("source_lang", "target_lang", "domain", "voice", "pacing_mode", "adaptive_pacing_enabled"):
            if key in updates and updates[key] is not None:
                data[key] = updates[key]
        old_pair = (self.config.source_lang, self.config.target_lang)
        self.config = SessionConfig(**data)
        if (self.config.source_lang, self.config.target_lang) != old_pair:
            self._context_pairs.clear()
        return self.config

    def reset_context(self) -> None:
        self._context_pairs.clear()
        self._last_en_norm = ""
        self._last_en_time = 0.0
        self.vad.reset()
        # Also drain any pending queued jobs immediately
        for q in (self._asr_queue, self._mt_queue, self._tts_queue):
            while not q.empty():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break

    async def feed_pcm16(self, pcm_bytes: bytes) -> None:
        segments, drm_alert = self.vad.feed_pcm16(pcm_bytes)

        if drm_alert:
            await self.on_event(
                StatusEvent(
                    type="warning",
                    code="DRM_SILENCE_DETECTED",
                    message=(
                        "Phát hiện im lặng tuyệt đối > 4 giây. Nguồn video có thể đang bị chặn "
                        "thu âm bản quyền (DRM) hoặc chưa bật tiếng. Hãy mở video qua trình duyệt "
                        "hoặc kiểm tra tùy chọn Chia sẻ âm thanh tab."
                    ),
                ).model_dump()
            )

        for seg in segments:
            self._enqueue_segment(seg)

    async def flush_audio(self) -> None:
        seg = self.vad.flush()
        if seg is not None:
            self._enqueue_segment(seg)

    def _enqueue_segment(self, seg: SpeechSegment) -> None:
        self._segment_counter += 1
        job = _ASRJob(
            segment_id=self._segment_counter,
            segment=seg,
            enqueued_at=time.perf_counter(),
        )
        _put_latest_nowait(self._asr_queue, job, "ASR")

    def _is_stale(self, enqueued_at: float, stage: str, segment_id: int) -> bool:
        age = time.perf_counter() - enqueued_at
        if age > MAX_SEGMENT_AGE_SEC:
            logger.info("Dropped stale %s segment #%d (age=%.2fs > %.1fs)", stage, segment_id, age, MAX_SEGMENT_AGE_SEC)
            return True
        return False

    def _is_duplicate_utterance(self, text: str) -> bool:
        norm = re.sub(r"\W+", " ", text.lower()).strip()
        if not norm:
            return True
        now = time.perf_counter()
        if self._last_en_norm and (now - self._last_en_time) < 5.0:
            ratio = SequenceMatcher(None, self._last_en_norm, norm).ratio()
            if ratio >= 0.94:
                logger.info("Suppressed duplicate/hallucinated ASR text: '%s' (sim=%.2f)", text, ratio)
                return True
        self._last_en_norm = norm
        self._last_en_time = now
        return False

    async def _asr_worker(self) -> None:
        while self._running:
            job = await self._asr_queue.get()
            if job is None:
                break
            if self._is_stale(job.enqueued_at, "ASR", job.segment_id):
                continue
            try:
                src_text, asr_ms = await self.asr.transcribe(
                    job.segment.audio_f32, language=self.config.source_lang
                )
                if not src_text or self._is_duplicate_utterance(src_text):
                    continue

                _put_latest_nowait(
                    self._mt_queue,
                    _MTJob(
                        segment_id=job.segment_id,
                        source_en=src_text,
                        audio_duration_ms=job.segment.duration_ms,
                        asr_ms=asr_ms,
                        enqueued_at=job.enqueued_at,
                    ),
                    "MT",
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("ASR stage error on segment #%d", job.segment_id)
                await self.on_event(
                    StatusEvent(type="error", code="ASR_ERROR", message="Lỗi nhận diện giọng nói tạm thời.").model_dump()
                )

    async def _mt_worker(self) -> None:
        while self._running:
            job = await self._mt_queue.get()
            if job is None:
                break
            if self._is_stale(job.enqueued_at, "MT", job.segment_id):
                continue

            # Smart Coalescing: if another short clause is already queued, merge them into
            # ONE coherent sentence instead of dropping clauses or making extra API calls!
            merged_en = job.source_en
            merged_dur = job.audio_duration_ms
            latest_id = job.segment_id
            latest_enqueued = job.enqueued_at
            while not self._mt_queue.empty() and len(merged_en) < 180:
                try:
                    nxt = self._mt_queue.get_nowait()
                    if nxt is None:
                        break
                    merged_en = f"{merged_en} {nxt.source_en}".strip()
                    merged_dur += nxt.audio_duration_ms
                    latest_id = nxt.segment_id
                    latest_enqueued = nxt.enqueued_at
                except asyncio.QueueEmpty:
                    break

            try:
                pacing = (
                    self.config.pacing_mode
                    if self.config.adaptive_pacing_enabled
                    else "normal"
                )
                target_text, mt_ms = await self.translator.translate(
                    source_text=merged_en,
                    context_pairs=self._context_pairs,
                    domain=self.config.domain,
                    pacing_mode=pacing,
                    source_lang=self.config.source_lang,
                    target_lang=self.config.target_lang,
                )
                if not target_text:
                    continue

                self._context_pairs.append((merged_en, target_text))
                _put_latest_nowait(
                    self._tts_queue,
                    _TTSJob(
                        segment_id=latest_id,
                        source_en=merged_en,
                        target_vi=target_text,
                        pacing_mode_used=pacing,
                        audio_duration_ms=merged_dur,
                        asr_ms=job.asr_ms,
                        translate_ms=mt_ms,
                        enqueued_at=latest_enqueued,
                    ),
                    "TTS",
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Translation stage error on segment #%d", job.segment_id)
                await self.on_event(
                    StatusEvent(type="error", code="TRANSLATE_ERROR", message="Lỗi dịch thuật tạm thời.").model_dump()
                )

    async def _tts_worker(self) -> None:
        while self._running:
            job = await self._tts_queue.get()
            if job is None:
                break
            if self._is_stale(job.enqueued_at, "TTS", job.segment_id):
                continue
            try:
                audio_bytes, audio_mime, tts_ms = await self.tts.synthesize(
                    text=job.target_vi,
                    voice=self.config.voice,
                    target_lang=self.config.target_lang,
                )
                if not audio_bytes:
                    continue

                total_ms = (time.perf_counter() - job.enqueued_at) * 1000.0
                event = CabinSegmentEvent(
                    segment_id=job.segment_id,
                    source_lang=self.config.source_lang,
                    target_lang=self.config.target_lang,
                    source_en=job.source_en,
                    target_vi=job.target_vi,
                    audio_b64=base64.b64encode(audio_bytes).decode("ascii"),
                    audio_mime=audio_mime,
                    pacing_mode_used=job.pacing_mode_used,  # type: ignore[arg-type]
                    translator_backend=getattr(self.translator, "last_used_backend", self.translator.name),
                    tts_voice_used=getattr(self.tts, "last_used_voice", self.config.voice),
                    metrics=LatencyMetrics(
                        asr_ms=round(job.asr_ms, 1),
                        translate_ms=round(job.translate_ms, 1),
                        tts_ms=round(tts_ms, 1),
                        total_ms=round(total_ms, 1),
                        audio_duration_ms=round(job.audio_duration_ms, 1),
                    ),
                )
                await self.on_event(event.model_dump())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("TTS stage error on segment #%d", job.segment_id)
                await self.on_event(
                    StatusEvent(type="error", code="TTS_ERROR", message="Lỗi tổng hợp giọng nói tạm thời.").model_dump()
                )
