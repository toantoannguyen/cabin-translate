# Cabin Translate — Android Mobile App (Kotlin)

Ứng dụng Android (Android 10+ / API 29+) thực hiện **Dịch Cabin Thời Gian Thực Đa Nền Tảng** kết nối WebSocket tới Backend GPU RTX 3050 Ti trên Laptop.

## Tính năng cốt lõi đã cài đặt
1. **Chế độ 1 — Dịch Cabin Nổi (Floating Overlay):**
   - Bắt trực tiếp âm thanh phát ra từ trình duyệt (**Chrome, Firefox, Edge: YouTube web, Coursera, TED, CNN...**) hoặc các app không chặn DRM qua `AudioPlaybackCapture` (16kHz PCM16 Mono).
   - **Chống lặp âm thanh 2 lớp:** `excludeUid(Process.myUid())` + chỉ capture `USAGE_MEDIA` trong khi phát giọng TTS trên `USAGE_ASSISTANCE_ACCESSIBILITY`.
   - **Tự động hạ tiếng gốc (Audio Ducking):** `AudioManager.requestAudioFocus(AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)` tự hạ âm lượng video gốc xuống ~20% khi giọng Việt đọc và tự trả lại khi ngừng.
   - **Bong bóng nổi kéo-thả (`FloatingOverlayController`):** hiển thị phụ đề phụ, độ trễ, tốc độ Adaptive Pacing, cảnh báo DRM, nút Tắt tiếng/Thu gọn/Dừng.
2. **Chế độ 2 — Trình Duyệt Dịch Cabin (In-App Universal Browser) + Share Intent:**
   - Nhận link chia sẻ trực tiếp từ bất kỳ app nào (**YouTube / TikTok / Facebook → Chia sẻ → Cabin Translate**).
   - Có thanh kéo điều chỉnh âm lượng `<video>` gốc bằng JavaScript và tách capture theo `USAGE_MEDIA` (không bị chặn DRM).
3. **Thuật toán Adaptive Pacing (`AdaptivePacingPlayer`):**
   - Tự điều tốc giữ nguyên cao độ giọng (`PlaybackParams.setSpeed`: `1.00x → 1.12x → 1.25x → 1.35x`) và phản hồi chế độ nén câu (`normal / concise / summary`) về Backend khi hàng đợi $Q_{dur}$ tăng.

## Cách build và cài lên điện thoại Android thật
1. **Bật Backend trên Laptop:** Chạy `..\start_server.ps1` (Server lắng nghe `0.0.0.0:8000`, IP Wi-Fi hiện tại của Laptop: `192.168.1.102:8000`).
   - *Lưu ý tường lửa Windows:* Nếu điện thoại bấm **Test** không vào được, mở PowerShell (Admin) chạy 1 lần:
     ```powershell
     New-NetFirewallRule -DisplayName "CabinTranslate8000" -Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow
     ```
2. **Mở dự án trong Android Studio:**
   - Mở **Android Studio** → **Open** → chọn thư mục `C:\Users\ADMIN\.gemini\antigravity\scratch\cabin-translate\android-app`.
   - Lần đầu mở, Android Studio sẽ tự tải SDK Platform 35 & đồng bộ Gradle (~1–2 phút).
3. **Chạy trên điện thoại Android 10+:**
   - Bật **Tùy chọn nhà phát triển (Developer Options)** → bật **Gỡ lỗi USB (USB Debugging)** trên điện thoại Android → cắm cáp USB vào Laptop (đảm bảo điện thoại và Laptop dùng **chung Wi-Fi** hoặc phát Hotspot từ điện thoại).
   - Nhấn nút **Run (▶)** trong Android Studio (hoặc menu **Build → Build APK(s)** để xuất file `.apk` chép sang điện thoại cài tay).
4. **Trải nghiệm:**
   - Bấm **Test** ở ô địa chỉ Server để xác nhận kết nối xanh (`✅ Kết nối OK!`).
   - Chọn **🚀 Bật Dịch Cabin Nổi** → cấp quyền Hiển thị trên app khác & Bắt âm thanh → mở **Chrome (m.youtube.com / TED / Coursera)** phát video bất kỳ và nghe giọng dịch cabin trực tiếp!
