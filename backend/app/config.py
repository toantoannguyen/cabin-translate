"""Configuration for Cabin Translate Backend."""

from pathlib import Path
from typing import Dict
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = PROJECT_ROOT / ".env"

PIPER_MODELS_DIR = BACKEND_ROOT / "models" / "piper" / "vi" / "vi_VN"

DEFAULT_PIPER_MODEL = (
    PIPER_MODELS_DIR / "vais1000" / "medium" / "vi_VN-vais1000-medium.onnx"
)
PIPER_VIVOS_MODEL = (
    PIPER_MODELS_DIR / "vivos" / "x_low" / "vi_VN-vivos-x_low.onnx"
)
PIPER_25H_MODEL = (
    PIPER_MODELS_DIR / "25hours_single" / "low" / "vi_VN-25hours_single-low.onnx"
)

DOMAIN_PRESETS: Dict[str, str] = {
    "general": (
        "Tự động nhận diện chủ đề video: dịch tự nhiên, trôi chảy như thuyết minh viên chuyên nghiệp; "
        "tự giữ nguyên các thuật ngữ chuyên ngành quốc tế phổ biến (IT, AI, kinh tế, khoa học như "
        "API, server, latency, ROI, KPI...) khi ngữ cảnh phù hợp thay vì dịch gượng ép."
    ),
    "it": (
        "Công nghệ thông tin & Lập trình (IT/AI): giữ nguyên các thuật ngữ chuyên ngành phổ biến "
        "(API, database, framework, model, latency, backend, cloud, token, Docker...) thay vì dịch gượng ép."
    ),
    "business": (
        "Kinh tế & Kinh doanh: dùng văn phong chuyên nghiệp, chính xác thuật ngữ tài chính, "
        "marketing, đầu tư (ROI, KPI, doanh thu, biên lợi nhuận, chuỗi cung ứng...)."
    ),
    "academic": (
        "Học thuật & Khoa học (Coursera/MIT/TED): dịch mạch lạc, giữ đúng khái niệm khoa học "
        "và logic lập luận của giảng viên."
    ),
}

LANGUAGE_OPTIONS: Dict[str, str] = {
    "en": "Tiếng Anh (English)",
    "vi": "Tiếng Việt (Vietnamese)",
    "zh": "Tiếng Trung (Chinese)",
    "ja": "Tiếng Nhật (Japanese)",
    "ko": "Tiếng Hàn (Korean)",
}

SOURCE_LANGUAGE_OPTIONS: Dict[str, str] = {
    "auto": "Tự động nhận diện (Auto)",
    **LANGUAGE_OPTIONS,
}

VOICE_OPTIONS: Dict[str, str] = {
    "gtts:auto": "Google TTS — Giọng chuẩn dấu, dễ nghe (~250ms, khuyên dùng Live)",
    "gemini:Kore": "Gemini Studio — Nữ truyền cảm tự nhiên nhất (Đa ngôn ngữ)",
    "gemini:Aoede": "Gemini Studio — Nữ ấm áp (Đa ngôn ngữ)",
    "gemini:Puck": "Gemini Studio — Nam trẻ trung (Đa ngôn ngữ)",
    "gemini:Charon": "Gemini Studio — Nam trầm phát thanh viên (Đa ngôn ngữ)",
    "piper:vais1000": "Piper Offline — Nữ Việt (~60ms, không cần mạng)",
    "piper:vivos:8": "Piper Offline — Nam Trầm (~40ms, không cần mạng)",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Gemini API
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_transcribe_model: str = "gemini-3.5-flash-lite"
    gemini_live_translate_model: str = "gemini-4-live-translate"

    # ASR Provider: "auto" (Local GPU Whisper if installed, else Cloud Gemini), "local", or "gemini"
    asr_provider: str = "auto"

    # Faster-Whisper ASR (multilingual 'small' supports EN/VI/ZH/JA/KO on RTX 3050 Ti CUDA)
    whisper_model: str = "small"
    whisper_device: str = "auto"  # auto | cuda | cpu
    whisper_compute_type: str = "int8_float16"

    # Default language pair
    default_source_lang: str = "en"
    default_target_lang: str = "vi"

    # TTS (Default: Google Fast TTS — crisp Vietnamese tones ~250ms; Gemini Studio & Piper Offline available)
    tts_default_voice: str = "gtts:auto"
    piper_model_path: str = str(DEFAULT_PIPER_MODEL)
    piper_vivos_path: str = str(PIPER_VIVOS_MODEL)
    piper_25h_path: str = str(PIPER_25H_MODEL)
    tts_online_timeout_sec: float = 3.0

    # VAD / Simultaneous Cabin Chunking
    sample_rate: int = 16000
    vad_silence_ms: int = 340
    vad_min_speech_ms: int = 650
    vad_max_speech_ms: int = 2600
    vad_energy_threshold: float = 0.010
    drm_silence_alert_sec: float = 4.0

    # Server
    host: str = "0.0.0.0"
    port: int = 8000


settings = Settings()
