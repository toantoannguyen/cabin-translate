"""End-to-End Real-Time Expressive Speech-to-Speech Translation via Gemini 4 Live Translate.

Streams 16kHz PCM16 audio directly into `gemini-4-live-translate` (v1beta) and receives
24kHz PCM16 translated audio (with Instant Voice Replication preserving speaker emotion,
pitch, and pacing) plus live input/output transcriptions.
"""

import asyncio
import base64
import logging
import time
from typing import Awaitable, Callable, Optional

import numpy as np
from google import genai
from google.genai import types

from app.config import DOMAIN_PRESETS, LANGUAGE_OPTIONS, settings
from app.schemas import SessionConfig, StatusEvent

logger = logging.getLogger(__name__)

# Map our short UI language codes to BCP-47 codes expected by TranslationConfig
LIVE_LANG_MAP = {
    "vi": "vi",
    "en": "en",
    "zh": "zh",
    "ja": "ja",
    "ko": "ko",
}

PRESET_STUDIO_VOICES = {"Kore", "Aoede", "Puck", "Charon"}


class GeminiLiveTranslateSession:
    """
    Manages a live bidirectional WebSocket session to `gemini-4-live-translate`
    with automatic reconnection on config changes or server GoAway signals,
    AGC for quiet input audio, and Android DRM absolute-silence detection.
    """

    def __init__(
        self,
        api_key: str,
        on_event: Callable[[dict], Awaitable[None]],
        initial_config: Optional[SessionConfig] = None,
        model: str = "gemini-4-live-translate",
    ) -> None:
        self.api_key = api_key.strip()
        self.model = model
        self.on_event = on_event
        self.config = initial_config or SessionConfig(
            mode="live_e2e", voice="live:clone"
        )

        self._client = (
            genai.Client(api_key=self.api_key, http_options={"api_version": "v1beta"})
            if self.api_key
            else None
        )

        self._audio_in_queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue(maxsize=40)
        self._runner_task: Optional[asyncio.Task] = None
        self._running = False
        self._reconnect_event = asyncio.Event()

        # Lightweight AGC + DRM detector for quiet/blocked video sources
        self._agc_peak = 0.08
        self._zero_samples = 0
        self._drm_alert_sent = False
        self._drm_silence_samples = int(settings.sample_rate * settings.drm_silence_alert_sec)

        # Telemetry & live transcript accumulators
        self._segment_counter = 0
        self._speech_onset_ts: Optional[float] = None
        self._turn_first_audio_ms: Optional[float] = None

    async def start(self) -> None:
        if self._running:
            return
        if self._client is None:
            await self.on_event(
                StatusEvent(
                    type="error",
                    code="GEMINI_KEY_MISSING",
                    message="Chế độ End-to-End cần có GEMINI_API_KEY trong file .env.",
                ).model_dump()
            )
            return

        self._running = True
        self._runner_task = asyncio.create_task(self._session_loop(), name="gemini-live-e2e")

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._reconnect_event.set()
        if self._runner_task:
            self._runner_task.cancel()
            try:
                await self._runner_task
            except asyncio.CancelledError:
                pass
            self._runner_task = None

    def update_config(self, updates: dict) -> SessionConfig:
        old_key = (self.config.target_lang, self.config.domain, self.config.voice)
        data = self.config.model_dump()
        for key in (
            "mode",
            "source_lang",
            "target_lang",
            "domain",
            "voice",
            "pacing_mode",
            "adaptive_pacing_enabled",
        ):
            if key in updates and updates[key] is not None:
                data[key] = updates[key]
        self.config = SessionConfig(**data)

        new_key = (self.config.target_lang, self.config.domain, self.config.voice)
        if new_key != old_key:
            # Trigger clean reconnect so new target_lang / voice / domain takes effect
            self._reconnect_event.set()
        return self.config

    def reset_context(self) -> None:
        self._zero_samples = 0
        self._drm_alert_sent = False
        self._speech_onset_ts = None
        self._turn_first_audio_ms = None
        # Reconnect fresh session to clear server-side conversation history
        self._reconnect_event.set()

    async def flush_audio(self) -> None:
        # Send 0.8s of silence so Gemini Live VAD cleanly closes the final utterance
        silence = b"\x00" * int(16000 * 2 * 0.8)
        try:
            self._audio_in_queue.put_nowait(silence)
        except asyncio.QueueFull:
            pass

    async def feed_pcm16(self, pcm_bytes: bytes) -> None:
        if not self._running or not pcm_bytes:
            return

        usable_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable_len == 0:
            return

        arr = np.frombuffer(pcm_bytes[:usable_len], dtype=np.int16)

        # DRM absolute digital silence detector
        max_abs = int(np.max(np.abs(arr)))
        if max_abs == 0:
            self._zero_samples += len(arr)
            if self._zero_samples >= self._drm_silence_samples and not self._drm_alert_sent:
                self._drm_alert_sent = True
                await self.on_event(
                    StatusEvent(
                        type="warning",
                        code="DRM_SILENCE_DETECTED",
                        message=(
                            "Phát hiện im lặng tuyệt đối > 4 giây. Nguồn video có thể bị chặn DRM "
                            "hoặc chưa bật tiếng."
                        ),
                    ).model_dump()
                )
        else:
            self._zero_samples = 0
            self._drm_alert_sent = False

        # Normalize very quiet video audio gently so Gemini Live hears clearly even at low volume
        f32 = arr.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(f32 * f32) + 1e-12))
        if rms > 0.008 and self._speech_onset_ts is None:
            self._speech_onset_ts = time.perf_counter()

        if rms > 0.0005:
            peak = float(np.max(np.abs(f32)))
            if peak > self._agc_peak:
                self._agc_peak = 0.65 * self._agc_peak + 0.35 * peak
            else:
                self._agc_peak = 0.95 * self._agc_peak + 0.05 * max(peak, 0.008)
            gain = min(10.0, max(1.0, 0.28 / max(self._agc_peak, 0.008)))
            if gain > 1.25:
                pcm_bytes = np.clip(f32 * gain * 32767.0, -32768, 32767).astype(np.int16).tobytes()

        # Drop oldest audio chunk if network backs up
        while self._audio_in_queue.full():
            try:
                self._audio_in_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        self._audio_in_queue.put_nowait(pcm_bytes)

    def _build_live_config(self) -> tuple[types.LiveConnectConfig, str]:
        tgt_code = LIVE_LANG_MAP.get(self.config.target_lang, "vi")
        tgt_name = LANGUAGE_OPTIONS.get(self.config.target_lang, self.config.target_lang)
        domain_desc = DOMAIN_PRESETS.get(self.config.domain, DOMAIN_PRESETS["general"])

        sys_inst = (
            f"Bạn là phiên dịch viên lồng tiếng cabin trực tiếp sang {tgt_name}. "
            f"Chuyên ngành: {domain_desc} "
            "Dịch tự nhiên, truyền cảm, bám sát cảm xúc, nhịp nói và ngữ điệu của diễn giả gốc."
        )

        # Default: omit speech_config -> Instant Voice Replication (mirrors speaker's own voice & emotion!)
        speech_cfg = None
        voice_label = "live:clone (Nhân bản giọng gốc)"
        if self.config.voice.startswith("gemini:"):
            vname = self.config.voice.split(":", 1)[1]
            if vname in PRESET_STUDIO_VOICES:
                speech_cfg = types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=vname)
                    )
                )
                voice_label = f"live:{vname}"

        cfg = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            translation_config=types.TranslationConfig(
                target_language_code=tgt_code,
                echo_target_language=False,
            ),
            system_instruction=sys_inst,
            speech_config=speech_cfg,
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
        )
        return cfg, voice_label

    async def _session_loop(self) -> None:
        while self._running:
            self._reconnect_event.clear()
            cfg, voice_label = self._build_live_config()
            try:
                logger.info(
                    "Connecting Gemini Live Translate (%s) | target=%s | voice=%s",
                    self.model,
                    self.config.target_lang,
                    voice_label,
                )
                async with self._client.aio.live.connect(model=self.model, config=cfg) as session:
                    await self.on_event(
                        StatusEvent(
                            type="status",
                            code="LIVE_E2E_READY",
                            message=f"🎭 Đã bật chế độ End-to-End Cảm xúc ({voice_label}).",
                            details={"mode": "live_e2e", "voice": voice_label},
                        ).model_dump()
                    )

                    sender_task = asyncio.create_task(self._sender_loop(session))
                    receiver_task = asyncio.create_task(self._receiver_loop(session, voice_label))
                    reconnect_waiter = asyncio.create_task(self._reconnect_event.wait())

                    done, pending = await asyncio.wait(
                        {sender_task, receiver_task, reconnect_waiter},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for t in pending:
                        t.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)

                    # Re-raise unexpected errors from sender/receiver for logging & clean retry
                    for t in done:
                        if t is not reconnect_waiter and not t.cancelled():
                            exc = t.exception()
                            if exc is not None:
                                raise exc

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Gemini Live Translate session error: %s", exc)
                if not self._running:
                    break
                await self.on_event(
                    StatusEvent(
                        type="warning",
                        code="LIVE_E2E_RECONNECT",
                        message=f"Đang kết nối lại Gemini Live Translate ({exc})...",
                    ).model_dump()
                )
                await asyncio.sleep(1.5)

    async def _sender_loop(self, session) -> None:
        while self._running and not self._reconnect_event.is_set():
            pcm = await self._audio_in_queue.get()
            if pcm is None:
                break
            await session.send_realtime_input(
                audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
            )

    async def _receiver_loop(self, session, voice_label: str) -> None:
        in_buf: list[str] = []
        out_buf: list[str] = []
        pcm_batch = bytearray()
        # Batch ~160ms of 24kHz PCM16 (24000 * 2 * 0.16 = 7680 bytes) for smooth low-overhead streaming
        BATCH_BYTES = 7680
        flush_timer_task: Optional[asyncio.Task] = None

        async def flush_pcm_batch() -> None:
            if not pcm_batch:
                return
            raw = bytes(pcm_batch)
            pcm_batch.clear()
            # Filter out near-silent zero-padding frames emitted by Live Translate between turns
            # so Audio Ducking releases cleanly during pauses!
            usable = len(raw) - (len(raw) % 2)
            if usable <= 0:
                return
            arr = np.frombuffer(raw[:usable], dtype=np.int16)
            if int(np.max(np.abs(arr))) < 45:
                return

            latency_ms = self._turn_first_audio_ms or 1400.0
            await self.on_event(
                {
                    "type": "live_audio",
                    "pcm_b64": base64.b64encode(raw[:usable]).decode("ascii"),
                    "sample_rate": 24000,
                    "latency_ms": round(latency_ms, 1),
                    "voice_used": voice_label,
                }
            )

        async def emit_transcript_now() -> None:
            src_text = "".join(in_buf).strip()
            tgt_text = "".join(out_buf).strip()
            if not src_text and not tgt_text:
                return
            in_buf.clear()
            out_buf.clear()
            self._segment_counter += 1
            lat = round(self._turn_first_audio_ms or 1400.0, 1)
            await self.on_event(
                {
                    "type": "live_transcript",
                    "segment_id": self._segment_counter,
                    "source_lang": self.config.source_lang,
                    "target_lang": self.config.target_lang,
                    "source_en": src_text or "(Audio trực tiếp)",
                    "target_vi": tgt_text or "(Đang phát giọng End-to-End)",
                    "translator_backend": "gemini-4-live-translate",
                    "tts_voice_used": voice_label,
                    "pacing_mode_used": "live_e2e",
                    "metrics": {
                        "asr_ms": 0.0,
                        "translate_ms": lat,
                        "tts_ms": 0.0,
                        "total_ms": lat,
                    },
                }
            )
            self._speech_onset_ts = None
            self._turn_first_audio_ms = None

        def schedule_transcript_debounce() -> None:
            nonlocal flush_timer_task
            if flush_timer_task and not flush_timer_task.done():
                flush_timer_task.cancel()

            async def _delayed():
                await asyncio.sleep(0.9)
                await flush_pcm_batch()
                await emit_transcript_now()

            flush_timer_task = asyncio.create_task(_delayed())

        try:
            while self._running and not self._reconnect_event.is_set():
                async for response in session.receive():
                    if not self._running or self._reconnect_event.is_set():
                        break

                    if getattr(response, "go_away", None):
                        logger.info("Received Gemini Live GoAway — triggering seamless reconnect.")
                        self._reconnect_event.set()
                        break

                    sc = response.server_content
                    if not sc:
                        continue

                    if sc.model_turn and sc.model_turn.parts:
                        for part in sc.model_turn.parts:
                            if part.inline_data and part.inline_data.data:
                                if self._turn_first_audio_ms is None:
                                    if self._speech_onset_ts is not None:
                                        self._turn_first_audio_ms = min(
                                            9000.0, (time.perf_counter() - self._speech_onset_ts) * 1000.0
                                        )
                                    else:
                                        self._turn_first_audio_ms = 1400.0
                                pcm_batch.extend(part.inline_data.data)
                                if len(pcm_batch) >= BATCH_BYTES:
                                    await flush_pcm_batch()

                    if sc.input_transcription and sc.input_transcription.text:
                        in_buf.append(sc.input_transcription.text)

                    if sc.output_transcription and sc.output_transcription.text:
                        out_buf.append(sc.output_transcription.text)
                        cur_out = "".join(out_buf).strip()
                        # Emit immediately on sentence boundary punctuation or after 0.9s pause
                        if cur_out.endswith((".", "!", "?", "。", "！", "？")) and len(cur_out) >= 12:
                            if flush_timer_task and not flush_timer_task.done():
                                flush_timer_task.cancel()
                            await flush_pcm_batch()
                            await emit_transcript_now()
                        else:
                            schedule_transcript_debounce()

                    if sc.turn_complete:
                        if flush_timer_task and not flush_timer_task.done():
                            flush_timer_task.cancel()
                        await flush_pcm_batch()
                        await emit_transcript_now()
        finally:
            if flush_timer_task and not flush_timer_task.done():
                flush_timer_task.cancel()
