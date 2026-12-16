"""Smoke tests for VAD, Faster-Whisper ASR, Cabin Translator, and Edge-TTS."""

import asyncio
import numpy as np
import pytest

from app.pipeline.vad import StreamingVADChunker
from app.pipeline.asr import FasterWhisperASR
from app.pipeline.tts import MultiEngineTTS
from app.pipeline.translator import create_translator
from app.config import settings
from collections import deque


def test_vad_drm_silence_detector():
    vad = StreamingVADChunker(sample_rate=16000, drm_silence_alert_sec=1.0)
    # 1.2s of pure zero PCM16
    zeros = np.zeros(int(16000 * 1.2), dtype=np.int16).tobytes()
    segments, drm_alert = vad.feed_pcm16(zeros)
    assert segments == []
    assert drm_alert is True


def test_vad_segments_speech_and_pause():
    vad = StreamingVADChunker(
        sample_rate=16000,
        energy_threshold=0.01,
        silence_ms=300,
        min_speech_ms=500,
        max_speech_ms=3000,
    )
    # Force RMS fallback for synthetic sine-wave test
    vad._silero_session = None
    t = np.linspace(0, 1.0, 16000, endpoint=False)
    speech = (0.25 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16).tobytes()
    silence = np.zeros(int(16000 * 0.5), dtype=np.int16).tobytes()

    segs, drm = vad.feed_pcm16(speech + silence)
    assert drm is False
    assert len(segs) == 1
    assert segs[0].duration_ms >= 500


def test_vad_agc_handles_quiet_8_percent_volume():
    """Verify lowering YouTube volume to ~8% still produces normalized speech segments."""
    vad = StreamingVADChunker(
        sample_rate=16000,
        energy_threshold=0.010,
        silence_ms=300,
        min_speech_ms=500,
        max_speech_ms=2200,
    )
    vad._silero_session = None
    t = np.linspace(0, 1.0, 16000, endpoint=False)
    # Very quiet 8% volume signal (~0.015 peak, ~0.01 RMS -> scaled down to 0.008 peak)
    quiet_speech = (0.008 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16).tobytes()
    silence = np.zeros(int(16000 * 0.5), dtype=np.int16).tobytes()

    segs, drm = vad.feed_pcm16(quiet_speech + silence)
    assert drm is False
    assert len(segs) == 1
    # Verify output was boosted cleanly (~25x+ over 0.008 input) for Whisper
    assert float(np.max(np.abs(segs[0].audio_f32))) >= 0.20


@pytest.mark.asyncio
async def test_tts_and_translator_end_to_end():
    translator = create_translator(settings.gemini_api_key, settings.gemini_model)
    tts = MultiEngineTTS(
        settings.piper_model_path,
        settings.piper_vivos_path,
        settings.piper_25h_path,
        online_timeout_sec=2.0,
    )
    tts.warmup_sync()

    vi_text, mt_ms = await translator.translate(
        source_text="Hello everyone, welcome to this real-time cabin translation demo.",
        context_pairs=deque(),
        domain="it",
        pacing_mode="normal",
        source_lang="en",
        target_lang="vi",
    )
    assert len(vi_text) > 5
    assert mt_ms > 0

    audio_bytes, mime, tts_ms = await tts.synthesize(vi_text, voice="piper:vais1000", target_lang="vi")
    print(f"\n[MT+TTS Smoke] MT={mt_ms:.1f}ms ({translator.name}) | TTS={tts_ms:.1f}ms ({mime}, {len(audio_bytes)}B) | VI='{vi_text}'")
    assert mime == "audio/wav"
    assert len(audio_bytes) > 5000
    assert tts_ms < 1000.0

    # Verify VI -> VI passthrough reads full long Vietnamese paragraph without truncation (0ms MT)
    long_vi = (
        "Xin chào tất cả các bạn. Hôm nay chúng ta kiểm tra chế độ đọc nguyên văn tiếng Việt "
        "khi ngôn ngữ đầu vào và ngôn ngữ đầu ra giống nhau. Hệ thống phải giữ nguyên toàn bộ đoạn văn "
        "dài này mà không cắt bớt bất kỳ câu nào và tổng hợp thành âm thanh đầy đủ."
    )
    out_vi, pass_ms = await translator.translate(
        source_text=long_vi,
        context_pairs=deque(),
        source_lang="vi",
        target_lang="vi",
    )
    assert out_vi == long_vi
    assert pass_ms == 0.0

    # Verify VI -> EN translation + English Google TTS output
    en_out, en_mt_ms = await translator.translate(
        source_text="Hệ thống dịch cabin đa ngôn ngữ hoạt động theo thời gian thực.",
        context_pairs=deque(),
        source_lang="vi",
        target_lang="en",
    )
    en_audio, en_mime, en_tts_ms = await tts.synthesize(en_out, voice="piper:vais1000", target_lang="en")
    print(f"[VI->EN Smoke] MT={en_mt_ms:.1f}ms | TTS={en_tts_ms:.1f}ms ({tts.last_used_voice}) | EN='{en_out}'")
    assert en_mime == "audio/mpeg"
    assert len(en_audio) > 2000


@pytest.mark.asyncio
async def test_asr_loads_and_transcribes_tts_english():
    """Generate a real English speech clip via Edge-TTS, decode to PCM16, and verify Faster-Whisper ASR."""
    import edge_tts
    import subprocess
    import shutil

    comm = edge_tts.Communicate(
        "Machine learning latency is critical for real time voice translation.",
        voice="en-US-AriaNeural",
    )
    mp3 = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            mp3.extend(chunk["data"])

    ffmpeg = shutil.which("ffmpeg") or r"C:\Users\ADMIN\AppData\Local\Programs\ffmpeg\bin\ffmpeg.exe"
    proc = subprocess.run(
        [ffmpeg, "-i", "pipe:0", "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", "pipe:1"],
        input=bytes(mp3),
        capture_output=True,
        check=True,
    )
    audio_f32 = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0

    asr = FasterWhisperASR(
        model_size=settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
    )
    await asyncio.to_thread(asr.load_sync)
    text, asr_ms = await asr.transcribe(audio_f32)
    print(f"\n[ASR Smoke] device={asr.active_device} ({asr.active_compute_type}) | {asr_ms:.1f}ms | text='{text}'")
    assert "machine learning" in text.lower() or "translation" in text.lower()


@pytest.mark.asyncio
async def test_orchestrator_prevents_head_of_line_backlog():
    """Verify Latest-Wins queues + Max-Age TTL keep end-to-end latency bounded under burst load."""
    from app.pipeline.orchestrator import CabinSessionPipeline
    from app.pipeline.vad import SpeechSegment

    class _FastASR:
        def __init__(self):
            self.n = 0
            self.samples = [
                "First we inspect the microphone input buffer.",
                "Next the neural network predicts voice activity.",
                "Streaming architecture avoids blocking downstream workers.",
                "Latency stays low even when speakers talk quickly.",
                "Vietnamese synthesis finishes in under one hundred milliseconds.",
                "Adaptive pacing speeds up audio playback smoothly.",
                "Background music should not trigger false captions.",
                "Mobile clients connect over full duplex websockets.",
                "Audio ducking lowers the original video volume.",
                "Domain presets preserve technical vocabulary accurately.",
                "Real time interpretation requires concise phrasing.",
                "Finally we export metrics for our thesis evaluation.",
            ]
        async def transcribe(self, audio_f32, language="en", initial_prompt=""):
            await asyncio.sleep(0.05)
            text = self.samples[self.n % len(self.samples)]
            self.n += 1
            return text, 50.0

    class _FastMT:
        name = "mock-mt"
        async def translate(self, source_text, context_pairs, domain="general", pacing_mode="normal", source_lang="en", target_lang="vi", max_output_tokens=180):
            await asyncio.sleep(0.1)
            return f"Bản dịch cho: {source_text}", 100.0

    class _SlowTTS:
        async def synthesize(self, text, voice="", target_lang="vi", rate="+0%"):
            await asyncio.sleep(0.45)
            return b"RIFFfakewav", "audio/wav", 450.0

    received = []
    async def on_evt(evt):
        if evt.get("type") == "segment":
            received.append(evt)

    pipe = CabinSessionPipeline(_FastASR(), _FastMT(), _SlowTTS(), on_evt)
    await pipe.start()
    try:
        dummy_audio = np.zeros(16000, dtype=np.float32)
        # Flood 12 segments rapidly (every 100ms) while TTS takes 450ms
        for _ in range(12):
            pipe._enqueue_segment(SpeechSegment(audio_f32=dummy_audio, duration_ms=1000.0))
            await asyncio.sleep(0.1)
        await asyncio.sleep(1.5)
    finally:
        await pipe.stop()

    assert len(received) >= 2
    max_total_ms = max(e["metrics"]["total_ms"] for e in received)
    print(f"\n[Anti-Backlog Stress] delivered={len(received)}/12 | max_total_ms={max_total_ms:.1f}ms")
    assert max_total_ms < 2500.0


@pytest.mark.asyncio
async def test_anti_repeat_suppresses_hallucination_loop():
    """Verify repeating the same final sentence on scene pause/music is suppressed."""
    from app.pipeline.orchestrator import CabinSessionPipeline
    from app.pipeline.vad import SpeechSegment

    class _EchoASR:
        async def transcribe(self, audio_f32, language="en", initial_prompt=""):
            return "See you in the next video.", 20.0

    class _MockMT:
        name = "mock-mt"
        async def translate(self, source_text, context_pairs, domain="general", pacing_mode="normal", source_lang="en", target_lang="vi", max_output_tokens=180):
            return "Hẹn gặp lại trong video tiếp theo.", 20.0

    class _MockTTS:
        async def synthesize(self, text, voice="", target_lang="vi", rate="+0%"):
            return b"RIFFfakewav", "audio/wav", 20.0

    received = []
    async def on_evt(evt):
        if evt.get("type") == "segment":
            received.append(evt)

    pipe = CabinSessionPipeline(_EchoASR(), _MockMT(), _MockTTS(), on_evt)
    await pipe.start()
    try:
        dummy = np.zeros(16000, dtype=np.float32)
        for _ in range(5):
            pipe._enqueue_segment(SpeechSegment(audio_f32=dummy, duration_ms=1000.0))
            await asyncio.sleep(0.15)
        await asyncio.sleep(0.5)
    finally:
        await pipe.stop()

    assert len(received) == 1, f"Expected exactly 1 delivery (no repeat loop), got {len(received)}"


@pytest.mark.asyncio
async def test_continuous_multi_sentence_stream_never_stalls_or_repeats():
    """Stream 12s of real continuous English speech + 3s trailing silence in 100ms chunks."""
    import edge_tts
    import shutil
    import subprocess
    from app.pipeline.orchestrator import CabinSessionPipeline

    speech_text = (
        "Welcome to our computer science lecture on distributed streaming systems. "
        "First, real time voice translation requires capturing audio frames continuously without dropping packets. "
        "Second, voice activity detection separates human speech from background music accurately. "
        "Finally, adaptive pacing keeps the Vietnamese voice synchronized with the original speaker."
    )
    comm = edge_tts.Communicate(speech_text, voice="en-US-AriaNeural")
    mp3 = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            mp3.extend(chunk["data"])

    ffmpeg = shutil.which("ffmpeg") or r"C:\Users\ADMIN\AppData\Local\Programs\ffmpeg\bin\ffmpeg.exe"
    proc = subprocess.run(
        [ffmpeg, "-i", "pipe:0", "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", "pipe:1"],
        input=bytes(mp3),
        capture_output=True,
        check=True,
    )
    # Append 3.0 seconds of low ambient noise + silence after speech ends
    rng = np.random.default_rng(42)
    trailing_noise = (rng.normal(0, 40, size=16000 * 3)).astype(np.int16).tobytes()
    full_pcm = proc.stdout + trailing_noise

    asr = FasterWhisperASR(settings.whisper_model, settings.whisper_device, settings.whisper_compute_type)
    translator = create_translator(settings.gemini_api_key, settings.gemini_model)
    tts = MultiEngineTTS(
        settings.piper_model_path,
        settings.piper_vivos_path,
        settings.piper_25h_path,
        online_timeout_sec=2.0,
    )
    await asyncio.gather(
        asyncio.to_thread(asr.load_sync),
        asyncio.to_thread(tts.warmup_sync),
    )

    received = []
    async def on_evt(evt):
        if evt.get("type") == "segment":
            received.append(evt)
            m = evt["metrics"]
            print(
                f"  [Live Seg #{evt['segment_id']}] {m['total_ms']}ms "
                f"(ASR {m['asr_ms']} | MT {m['translate_ms']} [{evt['translator_backend']}] | TTS {m['tts_ms']}) "
                f"| EN='{evt['source_en']}' -> VI='{evt['target_vi']}'"
            )

    pipe = CabinSessionPipeline(asr, translator, tts, on_evt)
    await pipe.start()
    try:
        # Stream in 100ms chunks (3200 bytes @ 16kHz PCM16) at ~2x real-time
        chunk_bytes = 3200
        for offset in range(0, len(full_pcm), chunk_bytes):
            await pipe.feed_pcm16(full_pcm[offset : offset + chunk_bytes])
            await asyncio.sleep(0.05)
        await asyncio.sleep(2.0)
    finally:
        await pipe.stop()

    print(f"\n[Continuous Stream] Total delivered segments: {len(received)}")
    assert len(received) >= 4, f"Pipeline stalled! Expected >=4 continuous segments, got {len(received)}"
    # Verify no consecutive duplicate Vietnamese sentences
    vi_list = [r["target_vi"].lower().strip() for r in received]
    for a, b in zip(vi_list, vi_list[1:]):
        assert a != b, f"Detected repeated segment: '{a}'"


@pytest.mark.asyncio
async def test_live_e2e_translate_session():
    """Verify End-to-End Gemini 4 Live Translate streams 24kHz PCM audio + Vietnamese transcript."""
    import base64
    import shutil
    import subprocess
    import httpx
    from app.pipeline.live_e2e import GeminiLiveTranslateSession
    from app.schemas import SessionConfig

    if not settings.gemini_api_key.strip():
        pytest.skip("GEMINI_API_KEY not set")

    async with httpx.AsyncClient(timeout=5.0, headers={"User-Agent": "Mozilla/5.0"}) as h:
        r = await h.get(
            "https://translate.googleapis.com/translate_tts",
            params={
                "ie": "UTF-8",
                "client": "tw-ob",
                "tl": "en",
                "q": "Last one to leave the circle wins one hundred thousand dollars!",
            },
        )
        r.raise_for_status()
        mp3 = r.content

    ffmpeg = shutil.which("ffmpeg") or r"C:\Users\ADMIN\AppData\Local\Programs\ffmpeg\bin\ffmpeg.exe"
    pcm = subprocess.run(
        [ffmpeg, "-i", "pipe:0", "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", "pipe:1"],
        input=mp3,
        capture_output=True,
        check=True,
    ).stdout
    pcm += b"\x00" * (16000 * 2 * 2)

    audio_chunks = 0
    total_pcm_bytes = 0
    transcripts = []
    ready_ev = asyncio.Event()
    done_ev = asyncio.Event()

    async def on_evt(evt):
        nonlocal audio_chunks, total_pcm_bytes
        t = evt.get("type")
        if t == "status" and evt.get("code") == "LIVE_E2E_READY":
            ready_ev.set()
        elif t == "live_audio":
            audio_chunks += 1
            total_pcm_bytes += len(base64.b64decode(evt["pcm_b64"]))
        elif t == "live_transcript":
            transcripts.append(evt)
            done_ev.set()

    sess = GeminiLiveTranslateSession(
        settings.gemini_api_key,
        on_evt,
        SessionConfig(mode="live_e2e", target_lang="vi", voice="live:clone"),
    )
    await sess.start()
    try:
        await asyncio.wait_for(ready_ev.wait(), timeout=8.0)
        for i in range(0, len(pcm), 3200):
            await sess.feed_pcm16(pcm[i : i + 3200])
            await asyncio.sleep(0.08)
        await asyncio.wait_for(done_ev.wait(), timeout=12.0)
    finally:
        await sess.stop()

    print(
        f"\n[Live E2E Pass] chunks={audio_chunks} | pcm_bytes={total_pcm_bytes} "
        f"| latency={transcripts[0]['metrics']['total_ms']}ms "
        f"| EN='{transcripts[0]['source_en']}' -> VI='{transcripts[0]['target_vi']}'"
    )
    assert audio_chunks > 0
    assert total_pcm_bytes > 20000
    assert len(transcripts) >= 1
