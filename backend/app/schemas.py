"""Pydantic schemas for WebSocket messages and Pipeline data."""

from typing import Literal, Optional
from pydantic import BaseModel, Field

PacingMode = Literal["normal", "concise", "summary"]
PipelineMode = Literal["cascaded", "live_e2e"]
DomainKey = Literal["general", "it", "business", "academic"]
SourceLangKey = Literal["auto", "en", "vi", "zh", "ja", "ko"]
TargetLangKey = Literal["vi", "en", "zh", "ja", "ko"]


class SessionConfig(BaseModel):
    mode: PipelineMode = "cascaded"
    source_lang: SourceLangKey = "en"
    target_lang: TargetLangKey = "vi"
    domain: DomainKey = "general"
    voice: str = "gtts:auto"
    pacing_mode: PacingMode = "normal"
    adaptive_pacing_enabled: bool = True


class LatencyMetrics(BaseModel):
    asr_ms: float = 0.0
    translate_ms: float = 0.0
    tts_ms: float = 0.0
    total_ms: float = 0.0
    audio_duration_ms: float = 0.0


class CabinSegmentEvent(BaseModel):
    type: Literal["segment"] = "segment"
    segment_id: int
    source_lang: str = "en"
    target_lang: str = "vi"
    source_en: str  # kept as source_en for backward compatibility (holds source text in any source_lang)
    target_vi: str  # kept as target_vi for backward compatibility (holds translated text in target_lang)
    audio_b64: str
    audio_mime: str = "audio/wav"
    pacing_mode_used: PacingMode = "normal"
    translator_backend: str = "gemini"
    tts_voice_used: str = "piper:vais1000"
    metrics: LatencyMetrics = Field(default_factory=LatencyMetrics)


class StatusEvent(BaseModel):
    type: Literal["status", "warning", "error"] = "status"
    code: str
    message: str
    details: Optional[dict] = None


class TextTestRequest(BaseModel):
    text: str
    source_lang: SourceLangKey = "en"
    target_lang: TargetLangKey = "vi"
    domain: DomainKey = "general"
    voice: str = "gtts:auto"
    pacing_mode: PacingMode = "normal"
