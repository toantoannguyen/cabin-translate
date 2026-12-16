"""Streaming Stateful Silero VAD & Clause Chunker + AGC + DRM Silence Detector."""

from dataclasses import dataclass
from typing import List, Optional
import numpy as np


@dataclass
class SpeechSegment:
    audio_f32: np.ndarray  # mono float32 [-1.0, 1.0], 16kHz
    duration_ms: float


class StreamingVADChunker:
    """
    True stateful streaming Silero VAD ONNX (preserving LSTM h, c, and 64-sample context
    across 32ms frames) with Adaptive Gain Control (AGC) so lowering video volume
    never silences translation, plus Android DRM absolute-zero detector.
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        energy_threshold: float = 0.010,
        silence_ms: int = 320,
        min_speech_ms: int = 650,
        max_speech_ms: int = 2200,
        drm_silence_alert_sec: float = 4.0,
    ) -> None:
        self.sample_rate = sample_rate
        self.energy_threshold = energy_threshold
        self.silence_samples = int(sample_rate * silence_ms / 1000)
        self.min_speech_samples = int(sample_rate * min_speech_ms / 1000)
        self.max_speech_samples = int(sample_rate * max_speech_ms / 1000)
        self.first_chunk_max_samples = int(sample_rate * 1500 / 1000)
        self.drm_silence_samples = int(sample_rate * drm_silence_alert_sec)

        # Frame size: 32ms (512 samples @ 16kHz)
        self.frame_samples = 512
        self._residual = np.empty(0, dtype=np.float32)

        # Adaptive Gain Control (fast recovery after loud SFX/music so quiet speakers aren't missed)
        self._agc_peak = 0.08
        self._agc_target = 0.28
        self._agc_max_gain = 20.0
        self._noise_floor_rms = 0.00035

        # Active speech buffer
        self._speech_frames: List[np.ndarray] = []
        self._speech_sample_count = 0
        self._voiced_frame_count = 0
        self._total_frame_count = 0
        self._trailing_silence_samples = 0
        self._in_speech = False
        self._emitted_count = 0

        # Pre-roll buffer (~160ms before speech onset so first syllable isn't clipped)
        self._preroll_max = 5
        self._preroll: List[np.ndarray] = []

        # DRM absolute-zero detector
        self._zero_samples = 0
        self._drm_alert_sent = False

        # Stateful Silero VAD ONNX session + LSTM state (h, c) + 64-sample context
        self._silero_session = None
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._silero_ctx = np.zeros(64, dtype=np.float32)
        self._try_init_silero()

    def _try_init_silero(self) -> None:
        try:
            from faster_whisper.vad import get_vad_model

            model = get_vad_model()
            if hasattr(model, "session"):
                self._silero_session = model.session
        except Exception:
            self._silero_session = None

    def _reset_silero_state(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._silero_ctx = np.zeros(64, dtype=np.float32)

    def _apply_agc(self, frame: np.ndarray) -> tuple[np.ndarray, float]:
        """Normalize quiet video audio smoothly while keeping true silence quiet."""
        raw_rms = float(np.sqrt(np.mean(frame * frame) + 1e-12))
        if raw_rms < self._noise_floor_rms:
            return frame, raw_rms

        peak = float(np.max(np.abs(frame)))
        # Fast attack, responsive decay (~0.4s recovery after loud sounds)
        if peak > self._agc_peak:
            self._agc_peak = 0.65 * self._agc_peak + 0.35 * peak
        else:
            self._agc_peak = 0.94 * self._agc_peak + 0.06 * max(peak, 0.005)

        gain = min(self._agc_max_gain, max(1.0, self._agc_target / max(self._agc_peak, 0.005)))
        norm_frame = np.clip(frame * gain, -1.0, 1.0).astype(np.float32)
        return norm_frame, raw_rms

    def _is_speech_frame(self, norm_frame: np.ndarray, raw_rms: float) -> bool:
        if raw_rms < self._noise_floor_rms:
            return False

        norm_rms = float(np.sqrt(np.mean(norm_frame * norm_frame) + 1e-12))
        if self._silero_session is not None and len(norm_frame) == 512:
            try:
                inp = np.concatenate([self._silero_ctx, norm_frame])[np.newaxis, :]
                out, self._h, self._c = self._silero_session.run(
                    None,
                    {"input": inp, "h": self._h, "c": self._c},
                )
                self._silero_ctx = norm_frame[-64:].copy()
                prob = float(out.max())
                # Responsive hysteresis so continuous speakers & softer clauses are never dropped
                threshold = 0.28 if self._in_speech else 0.40
                return prob >= threshold and norm_rms >= 0.003
            except Exception:
                self._silero_session = None

        return norm_rms >= self.energy_threshold

    def feed_pcm16(self, pcm_bytes: bytes) -> tuple[List[SpeechSegment], bool]:
        """
        Feed raw 16-bit signed little-endian PCM bytes (16kHz mono).
        Returns (completed_segments, drm_silence_detected_now).
        """
        if not pcm_bytes:
            return [], False

        usable_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable_len == 0:
            return [], False

        int16_arr = np.frombuffer(pcm_bytes[:usable_len], dtype=np.int16)
        f32_arr = int16_arr.astype(np.float32) / 32768.0

        # DRM absolute digital silence check
        drm_alert = False
        if np.max(np.abs(int16_arr)) == 0:
            self._zero_samples += len(int16_arr)
            if self._zero_samples >= self.drm_silence_samples and not self._drm_alert_sent:
                drm_alert = True
                self._drm_alert_sent = True
        else:
            self._zero_samples = 0
            self._drm_alert_sent = False

        data = np.concatenate([self._residual, f32_arr]) if len(self._residual) else f32_arr
        segments: List[SpeechSegment] = []

        idx = 0
        total = len(data)
        while idx + self.frame_samples <= total:
            raw_frame = data[idx : idx + self.frame_samples]
            idx += self.frame_samples

            norm_frame, raw_rms = self._apply_agc(raw_frame)
            is_speech = self._is_speech_frame(norm_frame, raw_rms)

            if not self._in_speech:
                self._preroll.append(norm_frame)
                if len(self._preroll) > self._preroll_max:
                    self._preroll.pop(0)

                if is_speech:
                    self._in_speech = True
                    self._speech_frames = list(self._preroll)
                    self._speech_sample_count = sum(len(f) for f in self._speech_frames)
                    self._voiced_frame_count = 1
                    self._total_frame_count = len(self._speech_frames)
                    self._trailing_silence_samples = 0
            else:
                self._speech_frames.append(norm_frame)
                self._speech_sample_count += len(norm_frame)
                self._total_frame_count += 1

                if is_speech:
                    self._voiced_frame_count += 1
                    self._trailing_silence_samples = 0
                else:
                    self._trailing_silence_samples += len(norm_frame)

                active_max = (
                    self.first_chunk_max_samples
                    if self._emitted_count == 0
                    else self.max_speech_samples
                )

                natural_pause = (
                    self._trailing_silence_samples >= self.silence_samples
                    and self._speech_sample_count >= self.min_speech_samples
                )
                soft_dip_cut = (
                    self._speech_sample_count >= int(active_max * 0.78)
                    and not is_speech
                )
                hard_cap = self._speech_sample_count >= active_max

                if natural_pause or soft_dip_cut or hard_cap:
                    seg = self._flush_current()
                    if seg is not None:
                        segments.append(seg)
                        self._emitted_count += 1

        self._residual = data[idx:]
        return segments, drm_alert

    def flush(self) -> Optional[SpeechSegment]:
        if self._in_speech and self._speech_sample_count >= int(self.sample_rate * 0.45):
            return self._flush_current()
        self.reset()
        return None

    def _flush_current(self) -> Optional[SpeechSegment]:
        if not self._speech_frames:
            self._clear_speech_buffer()
            return None

        voiced_ratio = self._voiced_frame_count / max(1, self._total_frame_count)
        audio = np.concatenate(self._speech_frames)
        duration_ms = (len(audio) / self.sample_rate) * 1000.0
        self._clear_speech_buffer()

        # Peak-normalize segment cleanly for Whisper even when original video was very quiet
        peak = float(np.max(np.abs(audio)))
        if peak > 0.002:
            audio = np.clip(audio * min(8.0, 0.85 / peak), -1.0, 1.0).astype(np.float32)

        rms = float(np.sqrt(np.mean(audio * audio) + 1e-12))
        if voiced_ratio < 0.10 or rms < 0.003:
            return None
        return SpeechSegment(audio_f32=audio, duration_ms=duration_ms)

    def _clear_speech_buffer(self) -> None:
        self._speech_frames = []
        self._speech_sample_count = 0
        self._voiced_frame_count = 0
        self._total_frame_count = 0
        self._trailing_silence_samples = 0
        self._in_speech = False
        self._preroll = []

    def reset(self) -> None:
        self._residual = np.empty(0, dtype=np.float32)
        self._agc_peak = 0.08
        self._clear_speech_buffer()
        self._reset_silero_state()
        self._emitted_count = 0
        self._zero_samples = 0
        self._drm_alert_sent = False
