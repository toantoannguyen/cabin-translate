"""FastAPI Entrypoint for Cabin Translate Streaming Backend + Web Tester."""

import asyncio
import base64
from collections import deque
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import time

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import (
    LANGUAGE_OPTIONS,
    PROJECT_ROOT,
    SOURCE_LANGUAGE_OPTIONS,
    VOICE_OPTIONS,
    settings,
)
from app.pipeline.asr import BaseASR, create_asr
from app.pipeline.live_e2e import GeminiLiveTranslateSession
from app.pipeline.orchestrator import CabinSessionPipeline
from app.pipeline.translator import BaseTranslator, create_translator
from app.pipeline.tts import MultiEngineTTS
from app.schemas import CabinSegmentEvent, LatencyMetrics, StatusEvent, TextTestRequest

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)
logger = logging.getLogger("cabin-server")

asr_engine: BaseASR = create_asr(
    provider=settings.asr_provider,
    whisper_model=settings.whisper_model,
    whisper_device=settings.whisper_device,
    whisper_compute_type=settings.whisper_compute_type,
    gemini_api_key=settings.gemini_api_key,
    gemini_transcribe_model=settings.gemini_transcribe_model,
)
translator_engine: BaseTranslator = create_translator(
    api_key=settings.gemini_api_key,
    model=settings.gemini_model,
)
tts_engine: MultiEngineTTS = MultiEngineTTS(
    piper_model_path=settings.piper_model_path,
    piper_vivos_path=settings.piper_vivos_path,
    piper_25h_path=settings.piper_25h_path,
    gemini_api_key=settings.gemini_api_key,
    online_timeout_sec=settings.tts_online_timeout_sec,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("Pre-loading ASR (%s), TTS & warming up Translator...", getattr(asr_engine, "model_size", settings.whisper_model))
    tasks = [
        asyncio.to_thread(asr_engine.load_sync),
        asyncio.to_thread(tts_engine.warmup_sync),
    ]
    if hasattr(translator_engine, "warmup_sync"):
        tasks.append(asyncio.to_thread(translator_engine.warmup_sync))
    await asyncio.gather(*tasks)
    logger.info(
        "Cabin Translate Backend READY | ASR=%s (%s/%s) | Translator=%s | DefaultTTS=%s",
        getattr(asr_engine, "model_size", settings.whisper_model),
        getattr(asr_engine, "active_device", "unknown"),
        getattr(asr_engine, "active_compute_type", "unknown"),
        translator_engine.name,
        settings.tts_default_voice,
    )
    yield


ALLOWED_ORIGINS = {
    "https://cabin-translate-backend.onrender.com",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://localhost:7860",
    "http://127.0.0.1:7860",
}

MAX_WS_PER_IP = 3
MAX_WS_GLOBAL = 20
TEST_TEXT_MAX_CHARS = 1500
TEST_TEXT_RATE_LIMIT = 12  # max requests per IP per 60 seconds
TEST_TEXT_WINDOW_SEC = 60.0

_ws_active_global = 0
_ws_active_by_ip: dict[str, int] = {}
_test_text_hits: dict[str, deque[float]] = {}


def _extract_client_ip(headers, client) -> str:
    xff = headers.get("x-forwarded-for", "")
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    if client and getattr(client, "host", None):
        return str(client.host)
    return "unknown"


def _check_test_text_rate_limit(ip: str) -> None:
    now = time.monotonic()
    hits = _test_text_hits.setdefault(ip, deque())
    while hits and (now - hits[0]) > TEST_TEXT_WINDOW_SEC:
        hits.popleft()
    if len(hits) >= TEST_TEXT_RATE_LIMIT:
        raise HTTPException(
            status_code=429,
            detail="Quá nhiều yêu cầu trong 1 phút. Vui lòng thử lại sau ít giây.",
        )
    hits.append(now)


app = FastAPI(
    title="Cabin Translate Streaming Backend",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ALLOWED_ORIGINS),
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "live_e2e_available": bool(settings.gemini_api_key.strip()),
    }


@app.get("/api/info")
async def api_info():
    return {
        "source_languages": SOURCE_LANGUAGE_OPTIONS,
        "target_languages": LANGUAGE_OPTIONS,
        "voices": VOICE_OPTIONS,
        "default_voice": settings.tts_default_voice,
        "translator_backend": translator_engine.name,
        "asr_model": settings.whisper_model,
        "asr_device": asr_engine.active_device,
    }


@app.post("/api/test-text")
async def test_text(req: TextTestRequest, request: Request):
    """Quick 2-stage test (Multilingual Cabin Translation + TTS) with IP rate limit & size guard."""
    client_ip = _extract_client_ip(request.headers, request.client)
    _check_test_text_rate_limit(client_ip)
    if len(req.text) > TEST_TEXT_MAX_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"Đoạn văn bản vượt quá giới hạn {TEST_TEXT_MAX_CHARS} ký tự.",
        )
    t0 = time.perf_counter()
    target_text, mt_ms = await translator_engine.translate(
        source_text=req.text,
        context_pairs=deque(),
        domain=req.domain,
        pacing_mode=req.pacing_mode,
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        max_output_tokens=600,
    )
    audio_bytes, audio_mime, tts_ms = await tts_engine.synthesize(
        text=target_text,
        voice=req.voice,
        target_lang=req.target_lang,
    )
    total_ms = (time.perf_counter() - t0) * 1000.0
    return CabinSegmentEvent(
        segment_id=0,
        source_lang=req.source_lang,
        target_lang=req.target_lang,
        source_en=req.text,
        target_vi=target_text,
        audio_b64=base64.b64encode(audio_bytes).decode("ascii"),
        audio_mime=audio_mime,
        pacing_mode_used=req.pacing_mode,
        translator_backend=getattr(translator_engine, "last_used_backend", translator_engine.name),
        tts_voice_used=tts_engine.last_used_voice,
        metrics=LatencyMetrics(
            asr_ms=0.0,
            translate_ms=round(mt_ms, 1),
            tts_ms=round(tts_ms, 1),
            total_ms=round(total_ms, 1),
        ),
    )


@app.websocket("/ws/cabin")
async def cabin_websocket(ws: WebSocket):
    """
    Full-duplex WebSocket endpoint used by both Web Tester and Android Mobile App.
    Enforces Origin check (for browsers) + per-IP and global concurrent connection limits.
    """
    global _ws_active_global

    origin = ws.headers.get("origin", "").strip()
    if origin and origin not in ALLOWED_ORIGINS:
        logger.warning("Rejected WebSocket from unauthorized origin: %s", origin)
        await ws.close(code=1008, reason="Origin not allowed")
        return

    client_ip = _extract_client_ip(ws.headers, ws.client)
    ip_count = _ws_active_by_ip.get(client_ip, 0)
    if _ws_active_global >= MAX_WS_GLOBAL or ip_count >= MAX_WS_PER_IP:
        logger.warning(
            "Rejected WebSocket from %s (ip_active=%d/%d, global=%d/%d)",
            client_ip,
            ip_count,
            MAX_WS_PER_IP,
            _ws_active_global,
            MAX_WS_GLOBAL,
        )
        await ws.close(code=1013, reason="Server busy or too many connections")
        return

    _ws_active_global += 1
    _ws_active_by_ip[client_ip] = ip_count + 1
    pipeline: CabinSessionPipeline | GeminiLiveTranslateSession | None = None

    try:
        await ws.accept()
        send_lock = asyncio.Lock()

        async def safe_send(payload: dict) -> None:
            async with send_lock:
                try:
                    await ws.send_json(payload)
                except Exception:
                    pass

        active_mode = "cascaded"
        pipeline = CabinSessionPipeline(
            asr=asr_engine,
            translator=translator_engine,
            tts=tts_engine,
            on_event=safe_send,
        )
        await pipeline.start()

        async def switch_mode(new_mode: str, config_updates: dict) -> None:
            nonlocal active_mode, pipeline
            if new_mode not in ("cascaded", "live_e2e") or pipeline is None:
                return
            if new_mode == active_mode:
                pipeline.update_config(config_updates)
                return

            old_cfg = pipeline.config.model_dump()
            old_cfg.update({k: v for k, v in config_updates.items() if v is not None})
            old_cfg["mode"] = new_mode
            await pipeline.stop()

            from app.schemas import SessionConfig

            next_cfg = SessionConfig(**old_cfg)
            if new_mode == "live_e2e":
                pipeline = GeminiLiveTranslateSession(
                    api_key=settings.gemini_api_key,
                    on_event=safe_send,
                    initial_config=next_cfg,
                    model=settings.gemini_live_translate_model,
                )
            else:
                pipeline = CabinSessionPipeline(
                    asr=asr_engine,
                    translator=translator_engine,
                    tts=tts_engine,
                    on_event=safe_send,
                    initial_config=next_cfg,
                )
            active_mode = new_mode
            await pipeline.start()

        await safe_send(
            StatusEvent(
                type="status",
                code="CONNECTED",
                message="Đã kết nối Backend Dịch Cabin.",
                details={
                    "mode": active_mode,
                    "asr_device": asr_engine.active_device,
                    "asr_model": settings.whisper_model,
                    "translator_backend": translator_engine.name,
                    "live_e2e_available": bool(settings.gemini_api_key.strip()),
                },
            ).model_dump()
        )

        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break

            if "bytes" in message and message["bytes"] is not None:
                await pipeline.feed_pcm16(message["bytes"])
            elif "text" in message and message["text"] is not None:
                try:
                    data = json.loads(message["text"])
                except json.JSONDecodeError:
                    continue

                msg_type = data.get("type")
                if msg_type in ("config", "pacing"):
                    req_mode = data.get("mode")
                    if req_mode and req_mode != active_mode:
                        await switch_mode(req_mode, data)
                        updated = pipeline.config
                    else:
                        updated = pipeline.update_config(data)

                    if msg_type == "config":
                        await safe_send(
                            StatusEvent(
                                type="status",
                                code="CONFIG_UPDATED",
                                message="Đã cập nhật cấu hình phiên dịch.",
                                details=updated.model_dump(),
                            ).model_dump()
                        )
                elif msg_type == "flush":
                    await pipeline.flush_audio()
                elif msg_type == "reset":
                    pipeline.reset_context()
                    await safe_send(
                        StatusEvent(
                            type="status",
                            code="CONTEXT_RESET",
                            message="Đã xóa ngữ cảnh hội thoại.",
                        ).model_dump()
                    )
    except WebSocketDisconnect:
        pass
    finally:
        if pipeline is not None:
            await pipeline.stop()
        _ws_active_global = max(0, _ws_active_global - 1)
        remaining = _ws_active_by_ip.get(client_ip, 1) - 1
        if remaining <= 0:
            _ws_active_by_ip.pop(client_ip, None)
        else:
            _ws_active_by_ip[client_ip] = remaining


# Mount Web Tester UI
WEB_TESTER_DIR = PROJECT_ROOT / "web_tester"
if WEB_TESTER_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_TESTER_DIR)), name="static")

    @app.get("/")
    async def serve_index():
        return FileResponse(str(WEB_TESTER_DIR / "index.html"))
