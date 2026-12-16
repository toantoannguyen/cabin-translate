# Cabin Translate — Hệ thống Dịch Cabin Thời gian thực Đa nền tảng (Anh → Việt)

Dự án Đồ án Tốt nghiệp xây dựng ứng dụng **dịch cabin trực tiếp (Simultaneous Speech-to-Speech / Live TTS Dubbing)** theo kiến trúc Pipeline 3 tầng bất đồng bộ + Thuật toán điều tốc động **Adaptive Pacing**.

## Cấu trúc thư mục
- `backend/` — Server streaming FastAPI + WebSocket (`/ws/cabin`) dùng Python 3.12 (`uv`):
  - **VAD + DRM Silence Detector** (`app/pipeline/vad.py`)
  - **Tầng 1 (ASR):** `Faster-Whisper` chạy GPU NVIDIA CUDA (`app/pipeline/asr.py`)
  - **Tầng 2 (Dịch Cabin):** `Gemini` (`google-genai` Interactions API) kèm Sliding Window + Domain Preset + chế độ nén câu `normal / concise / summary` (`app/pipeline/translator.py`), có bộ dịch dự phòng miễn phí khi chưa điền API key.
  - **Tầng 3 (TTS tiếng Việt):** `Edge-TTS` (`vi-VN-HoaiMyNeural`, `vi-VN-NamMinhNeural`) tổng hợp trực tiếp trong RAM (`app/pipeline/tts.py`).
- `web_tester/` — Giao diện Web Studio dùng để test bắt tiếng trực tiếp từ **Tab trình duyệt (YouTube / Coursera / TED...)**, kiểm thử Adaptive Pacing và xuất CSV số liệu thực nghiệm.

## Cách chạy nhanh
1. (Tùy chọn, khuyên dùng) Sao chép `.env.example` thành `.env` và điền `GEMINI_API_KEY` (lấy miễn phí tại Google AI Studio).
2. Chạy Backend:
   ```powershell
   cd backend
   uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```
3. Mở trình duyệt Chrome/Edge tại `http://localhost:8000` → nhấn **"Bắt tiếng Tab (YouTube / Web)"** và chọn tab đang phát video tiếng Anh (tick chọn *Chia sẻ âm thanh của tab*).
