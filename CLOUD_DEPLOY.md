# Hướng dẫn Đẩy Backend lên Cloud Chạy 24/24 (Miễn phí / Chi phí thấp)

Backend đã được tối ưu sang chế độ **Cloud CPU siêu nhẹ (<100MB RAM, không cần GPU)**:
- **Chế độ End-to-End Cảm xúc:** chạy trực tiếp **`gemini-4-live-translate`** (nhân bản giọng & cảm xúc gốc).
- **Chế độ 3 tầng:** tự động chuyển Tầng 1 sang **`GeminiCloudASR` (`gemini-3.5-flash-lite` audio)** dùng **chung 1 `GEMINI_API_KEY`**, không cần tải Whisper/CUDA.

---

## Bước 1: Đẩy mã nguồn lên GitHub an toàn (Không lộ API Key)
File `.gitignore` đã tự động chặn `.env`, `.venv/`, `models/`, `local.properties` và file build nặng. Mở PowerShell tại thư mục dự án:

```powershell
cd C:\Users\ADMIN\.gemini\antigravity\scratch\cabin-translate
git init
git add .
git status   # Kiểm tra chắc chắn KHÔNG thấy file .env hay .venv/ trong danh sách!
git commit -m "Initial Cabin Translate Backend + Android App (Cloud Ready)"
git branch -M main
git remote add origin https://github.com/<TEN_GITHUB_CUA_BAN>/cabin-translate.git
git push -u origin main
```

---

## Bước 2: Chọn 1 trong 2 nền tảng Cloud Miễn phí tốt nhất

### ⭐ Cách 1: Render.com (Dễ nhất — tự động cập nhật mỗi lần `git push`)
1. Vào [https://render.com](https://render.com) → Đăng nhập bằng **GitHub**.
2. Chọn **New + → Blueprint** (hoặc **Web Service**) → chọn repo `cabin-translate` vừa đẩy lên.
   - Render sẽ tự đọc file `render.yaml` và `Dockerfile`.
3. Ở mục **Environment Variables**, dán giá trị thật cho biến **`GEMINI_API_KEY`**.
4. Nhấn **Create Web Service** → đợi ~2 phút build xong, bạn sẽ nhận được đường link HTTPS thật dạng:
   ```
   https://cabin-translate-backend.onrender.com
   ```
5. Kiểm tra nhanh bằng cách mở `https://cabin-translate-backend.onrender.com/health` trên trình duyệt → thấy `"status": "ok"` là thành công!
6. **Mẹo giữ thức 24/24 trên gói Free của Render:**
   - Gói Free của Render sẽ tự ngủ sau 15 phút không có truy cập.
   - Đăng ký tài khoản miễn phí tại [https://uptimerobot.com](https://uptimerobot.com) → tạo 1 **HTTP Monitor** trỏ tới `https://cabin-translate-backend.onrender.com/health` với chu kỳ **5 phút/lần** → server luôn thức 24/24 (hoặc nâng gói Starter \$7/tháng của Render / Railway \$5/tháng để chạy 24/7 chính thức).

### 🏆 Cách 2: Hugging Face Spaces (Miễn phí 16GB RAM, không cần thẻ tín dụng, 48h mới ngủ)
1. Vào [https://huggingface.co/new-space](https://huggingface.co/new-space) → đặt tên `cabin-translate` → chọn **Space SDK = Docker (Blank)** → **Free CPU Basic (2 vCPU, 16 GB RAM)** → **Create Space**.
2. Vào tab **Settings → Variables and secrets → New secret**:
   - Name: `GEMINI_API_KEY`
   - Value: *(dán key của bạn)*
3. Push trực tiếp code lên Space (hoặc upload `Dockerfile`, `backend/`, `web_tester/`):
   ```powershell
   git remote add hf https://huggingface.co/spaces/<TEN_HF_CUA_BAN>/cabin-translate
   git push hf main
   ```
4. Đợi build xong (~2 phút), đường link trực tiếp của bạn sẽ là:
   ```
   https://<TEN_HF_CUA_BAN>-cabin-translate.hf.space
   ```

---

## Bước 3: Kết nối App Android dùng 4G/5G 24/24 (Không cần bật Laptop nữa!)
1. Mở app **Cabin Translate** trên điện thoại Android.
2. Nhấn biểu tượng **`⚙️` (Cài đặt nâng cao)** ở góc phải trên cùng.
3. Dán link Cloud vừa tạo vào ô **Địa chỉ máy chủ xử lý**, ví dụ:
   - `https://cabin-translate-backend.onrender.com`
   - hoặc `https://<ten-hf>-cabin-translate.hf.space`
   *(App đã lập trình sẵn tự chuyển `https://` → `wss://` bảo mật cho WebSocket!)*
4. Bấm **Kiểm tra kết nối** → hiện **`✅ OK (cloud-api)`** → bấm **Lưu**.
5. Từ giờ bạn có thể **tắt hẳn Laptop**, mang điện thoại ra ngoài dùng **4G/5G** dịch video YouTube/Coursera/TED **24/24**!
