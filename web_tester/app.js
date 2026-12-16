// Cabin Translate Studio — WebSocket Audio Streamer + Adaptive Pacing TTS Player

const TARGET_SAMPLE_RATE = 16000;

const el = {
  badgeConn: document.getElementById("badge-conn"),
  badgeAsr: document.getElementById("badge-asr"),
  badgeMt: document.getElementById("badge-mt"),
  banner: document.getElementById("banner-warning"),
  btnTab: document.getElementById("btn-tab"),
  btnMic: document.getElementById("btn-mic"),
  btnStop: document.getElementById("btn-stop"),
  btnReset: document.getElementById("btn-reset"),
  btnExport: document.getElementById("btn-export"),
  selSrcLang: document.getElementById("sel-src-lang"),
  selTgtLang: document.getElementById("sel-tgt-lang"),
  btnSwapLang: document.getElementById("btn-swap-lang"),
  selMode: document.getElementById("sel-mode"),
  selDomain: document.getElementById("sel-domain"),
  selVoice: document.getElementById("sel-voice"),
  rngOrigVol: document.getElementById("rng-orig-vol"),
  lblOrigVol: document.getElementById("lbl-orig-vol"),
  chkPacing: document.getElementById("chk-pacing"),
  vuBar: document.getElementById("vu-bar"),
  mAsr: document.getElementById("m-asr"),
  mMt: document.getElementById("m-mt"),
  mTts: document.getElementById("m-tts"),
  mTotal: document.getElementById("m-total"),
  mQueue: document.getElementById("m-queue"),
  mSpeed: document.getElementById("m-speed"),
  txtQuick: document.getElementById("txt-quick"),
  btnQuick: document.getElementById("btn-quick"),
  logList: document.getElementById("log-list"),
  segCount: document.getElementById("seg-count"),
};

let ws = null;
let mediaStream = null;
let audioCtx = null;
let sourceNode = null;
let muteGainNode = null;
let duckGainNode = null;
let scriptNode = null;
let lastPacingModeSent = "normal";
let activeCaptureMode = null;
const experimentRows = [];

// === Adaptive Pacing TTS Audio Queue (Cascaded) + Zero-Gap 24kHz PCM Streamer (Live E2E) ===
const ttsQueue = []; // { url, durationSec, segmentId }
let isPlayingAudio = false;
let currentAudio = null;
let currentRemainingSec = 0;

let liveOutCtx = null;
let liveNextPlayTime = 0;

function getLiveBufferedSec() {
  if (!liveOutCtx) return 0;
  return Math.max(0, liveNextPlayTime - liveOutCtx.currentTime);
}

function enqueueLivePcmChunk(pcmB64, sampleRate = 24000, latencyMs = 0) {
  if (!liveOutCtx) {
    liveOutCtx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate });
    liveNextPlayTime = liveOutCtx.currentTime;
  }
  if (liveOutCtx.state === "suspended") {
    liveOutCtx.resume().catch(() => {});
  }

  const binary = atob(pcmB64);
  const byteLen = binary.length - (binary.length % 2);
  if (byteLen <= 0) return;

  const bytes = new Uint8Array(byteLen);
  for (let i = 0; i < byteLen; i++) bytes[i] = binary.charCodeAt(i);
  const int16 = new Int16Array(bytes.buffer);
  const float32 = new Float32Array(int16.length);
  for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768.0;

  const audioBuf = liveOutCtx.createBuffer(1, float32.length, sampleRate);
  audioBuf.copyToChannel(float32, 0);

  const src = liveOutCtx.createBufferSource();
  src.buffer = audioBuf;
  const qDur = getLiveBufferedSec();
  const { speed } = computeAdaptivePacing(qDur);
  src.playbackRate.value = speed;
  src.connect(liveOutCtx.destination);

  const now = liveOutCtx.currentTime;
  if (liveNextPlayTime < now) liveNextPlayTime = now + 0.02;
  src.start(liveNextPlayTime);
  liveNextPlayTime += audioBuf.duration / speed;

  if (latencyMs > 0) {
    el.mTotal.textContent = `${Math.round(latencyMs)} ms`;
  }
}

function getQueuedDurationSec() {
  let total = currentRemainingSec + getLiveBufferedSec();
  for (const item of ttsQueue) {
    total += item.durationSec;
  }
  return total;
}

function computeAdaptivePacing(qDurSec) {
  if (!el.chkPacing.checked) {
    return { speed: 1.0, mode: "normal" };
  }
  if (qDurSec <= 1.5) return { speed: 1.0, mode: "normal" };
  if (qDurSec <= 3.5) return { speed: 1.12, mode: "normal" };
  if (qDurSec <= 6.0) return { speed: 1.25, mode: "concise" };
  return { speed: 1.35, mode: "summary" };
}

function updatePacingHUD() {
  const qDur = getQueuedDurationSec();
  const { speed, mode } = computeAdaptivePacing(qDur);
  el.mQueue.textContent = `${qDur.toFixed(1)}s`;
  el.mSpeed.textContent = `${speed.toFixed(2)}x (${mode})`;

  if (currentAudio) {
    currentAudio.playbackRate = speed;
  }
  if (ws && ws.readyState === WebSocket.OPEN && mode !== lastPacingModeSent) {
    lastPacingModeSent = mode;
    ws.send(JSON.stringify({ type: "pacing", pacing_mode: mode, queue_duration_sec: qDur }));
  }
}

function updateDuckingGain() {
  if (!duckGainNode || !audioCtx || activeCaptureMode !== "tab") return;
  const userRatio = Number(el.rngOrigVol.value) / 100.0;
  const ttsActive = isPlayingAudio || getLiveBufferedSec() > 0.05;
  const targetGain = ttsActive
    ? userRatio
    : Math.min(1.0, userRatio > 0 ? userRatio * 1.8 : 0);
  duckGainNode.gain.setTargetAtTime(targetGain, audioCtx.currentTime, 0.12);
}

setInterval(() => {
  if (currentAudio && !currentAudio.paused && isFinite(currentAudio.duration)) {
    currentRemainingSec = Math.max(0, (currentAudio.duration - currentAudio.currentTime) / (currentAudio.playbackRate || 1));
  } else {
    currentRemainingSec = 0;
  }
  updateDuckingGain();
  updatePacingHUD();
}, 200);

async function enqueueTtsAudio(base64Audio, segmentId, audioMime = "audio/wav") {
  const binary = atob(base64Audio);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  const blob = new Blob([bytes], { type: audioMime });
  const url = URL.createObjectURL(blob);

  // Accurate duration estimate: 22.05kHz 16-bit mono WAV (~44.1KB/s) vs MP3 (~6KB/s)
  const bytesPerSec = audioMime.includes("wav") ? 44100 : 6000;
  const estDuration = Math.max(0.6, bytes.length / bytesPerSec);
  ttsQueue.push({ url, durationSec: estDuration, segmentId });

  // Drop stale items if adaptive pacing is enabled and queue > 10s
  if (el.chkPacing.checked) {
    while (getQueuedDurationSec() > 10.0 && ttsQueue.length > 2) {
      const dropped = ttsQueue.shift();
      URL.revokeObjectURL(dropped.url);
    }
  }

  updatePacingHUD();
  if (!isPlayingAudio) {
    playNextInQueue();
  }
}

function playNextInQueue() {
  if (ttsQueue.length === 0) {
    isPlayingAudio = false;
    currentAudio = null;
    currentRemainingSec = 0;
    updatePacingHUD();
    return;
  }
  isPlayingAudio = true;
  const item = ttsQueue.shift();
  const audio = new Audio(item.url);
  audio.preservesPitch = true;
  const { speed } = computeAdaptivePacing(getQueuedDurationSec() + item.durationSec);
  audio.playbackRate = speed;
  currentAudio = audio;

  audio.onended = () => {
    URL.revokeObjectURL(item.url);
    playNextInQueue();
  };
  audio.onerror = () => {
    URL.revokeObjectURL(item.url);
    playNextInQueue();
  };
  audio.play().catch((err) => {
    console.warn("Autoplay blocked:", err);
    URL.revokeObjectURL(item.url);
    playNextInQueue();
  });
}

// === Audio Downsampler (Browser SampleRate -> 16kHz Int16 PCM) ===
function downsampleToPcm16(float32Buffer, inputSampleRate) {
  if (inputSampleRate === TARGET_SAMPLE_RATE) {
    const out = new Int16Array(float32Buffer.length);
    for (let i = 0; i < float32Buffer.length; i++) {
      const s = Math.max(-1, Math.min(1, float32Buffer[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out.buffer;
  }
  const ratio = inputSampleRate / TARGET_SAMPLE_RATE;
  const newLength = Math.round(float32Buffer.length / ratio);
  const result = new Int16Array(newLength);
  let offsetResult = 0;
  let offsetBuffer = 0;
  while (offsetResult < result.length) {
    const nextOffsetBuffer = Math.round((offsetResult + 1) * ratio);
    let accum = 0;
    let count = 0;
    for (let i = offsetBuffer; i < nextOffsetBuffer && i < float32Buffer.length; i++) {
      accum += float32Buffer[i];
      count++;
    }
    const sample = count > 0 ? Math.max(-1, Math.min(1, accum / count)) : 0;
    result[offsetResult] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
    offsetResult++;
    offsetBuffer = nextOffsetBuffer;
  }
  return result.buffer;
}

function showBanner(msg) {
  if (!msg) {
    el.banner.classList.add("hidden");
    el.banner.textContent = "";
    return;
  }
  el.banner.textContent = msg;
  el.banner.classList.remove("hidden");
}

const LANG_FLAGS = {
  auto: "🌐",
  en: "🇬🇧",
  vi: "🇻🇳",
  zh: "🇨🇳",
  ja: "🇯🇵",
  ko: "🇰🇷",
};

function syncVoiceOptionsForTargetLang() {
  const isVi = el.selTgtLang.value === "vi";
  for (const opt of el.selVoice.options) {
    if (opt.dataset.viOnly === "true") {
      opt.disabled = !isVi;
    }
  }
  if (!isVi && el.selVoice.value.startsWith("piper:")) {
    el.selVoice.value = "gtts:auto";
  } else if (el.selVoice.selectedOptions[0]?.disabled) {
    el.selVoice.value = "gtts:auto";
  }
}

function appendSegmentLog(evt) {
  const empty = el.logList.querySelector(".empty-state");
  if (empty) empty.remove();

  const qDur = getQueuedDurationSec();
  const { speed } = computeAdaptivePacing(qDur);

  const m = evt.metrics || {};
  el.mAsr.textContent = `${Math.round(m.asr_ms || 0)} ms`;
  el.mMt.textContent = `${Math.round(m.translate_ms || 0)} ms`;
  el.mTts.textContent = `${Math.round(m.tts_ms || 0)} ms`;
  el.mTotal.textContent = `${Math.round(m.total_ms || 0)} ms`;

  experimentRows.push({
    timestamp: new Date().toISOString(),
    segment_id: evt.segment_id,
    asr_ms: m.asr_ms || 0,
    translate_ms: m.translate_ms || 0,
    tts_ms: m.tts_ms || 0,
    total_ms: m.total_ms || 0,
    queue_dur_sec: Number(qDur.toFixed(2)),
    playback_speed: speed,
    pacing_mode: evt.pacing_mode_used,
    adaptive_pacing: el.chkPacing.checked,
    source_en: evt.source_en,
    target_vi: evt.target_vi,
  });
  el.segCount.textContent = `${experimentRows.length} đoạn`;

  const srcFlag = LANG_FLAGS[evt.source_lang || el.selSrcLang.value] || "🌐";
  const tgtFlag = LANG_FLAGS[evt.target_lang || el.selTgtLang.value] || "🌐";
  const card = document.createElement("div");
  card.className = "seg-item";
  card.innerHTML = `
    <div class="seg-meta">
      <span>#${evt.segment_id} • ${evt.translator_backend} • voice: <strong>${evt.tts_voice_used || el.selVoice.value}</strong> • mode: <strong>${evt.pacing_mode_used}</strong></span>
      <span>ASR ${Math.round(m.asr_ms || 0)}ms | Dịch ${Math.round(m.translate_ms || 0)}ms | TTS ${Math.round(m.tts_ms || 0)}ms | Tổng <strong>${Math.round(m.total_ms || 0)}ms</strong></span>
    </div>
    <div class="seg-en">${srcFlag} ${escapeHtml(evt.source_en)}</div>
    <div class="seg-vi">${tgtFlag} ${escapeHtml(evt.target_vi)}</div>
  `;
  el.logList.prepend(card);
}

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function sendConfig() {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      type: "config",
      mode: el.selMode.value,
      source_lang: el.selSrcLang.value,
      target_lang: el.selTgtLang.value,
      domain: el.selDomain.value,
      voice: el.selVoice.value,
      adaptive_pacing_enabled: el.chkPacing.checked,
    }));
  }
}

async function startCapture(mode) {
  showBanner("");
  activeCaptureMode = mode;
  try {
    if (mode === "tab") {
      // suppressLocalAudioPlayback mutes the original YouTube tab speakers while
      // delivering 100% full-volume audio to our AI + Auto-Ducking mixer!
      mediaStream = await navigator.mediaDevices.getDisplayMedia({
        video: true,
        audio: {
          echoCancellation: false,
          noiseSuppression: false,
          autoGainControl: false,
          suppressLocalAudioPlayback: true,
        },
      });
      // Stop video track immediately; we only need tab audio
      mediaStream.getVideoTracks().forEach((t) => t.stop());
      if (mediaStream.getAudioTracks().length === 0) {
        stopCapture();
        showBanner("⚠️ Bạn chưa bật nút 'Chia sẻ âm thanh của tab' (Share tab audio). Hãy thử lại và tick chọn chia sẻ âm thanh nhé!");
        return;
      }
    } else {
      mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    }
  } catch (err) {
    showBanner(`Không thể bắt âm thanh: ${err.message}`);
    return;
  }

  const wsProto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${wsProto}://${location.host}/ws/cabin`);

  ws.onopen = () => {
    el.badgeConn.textContent = mode === "tab" ? "Đang dịch Tab" : "Đang dịch Micro";
    el.badgeConn.className = "badge badge-on";
    el.btnTab.disabled = true;
    el.btnMic.disabled = true;
    el.btnStop.disabled = false;
    sendConfig();

    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    audioCtx.resume().catch(() => {});
    sourceNode = audioCtx.createMediaStreamSource(mediaStream);
    scriptNode = audioCtx.createScriptProcessor(4096, 1, 1);
    scriptNode.onaudioprocess = (event) => {
      const input = event.inputBuffer.getChannelData(0);
      // VU meter
      let sum = 0;
      for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
      const rms = Math.sqrt(sum / input.length);
      el.vuBar.style.width = `${Math.min(100, Math.round(rms * 450))}%`;

      if (ws && ws.readyState === WebSocket.OPEN) {
        const pcm16 = downsampleToPcm16(input, audioCtx.sampleRate);
        ws.send(pcm16);
      }
    };
    // Branch A: 100% full-volume clean signal -> AI ScriptProcessor (muted at destination)
    muteGainNode = audioCtx.createGain();
    muteGainNode.gain.value = 0;
    sourceNode.connect(scriptNode);
    scriptNode.connect(muteGainNode);
    muteGainNode.connect(audioCtx.destination);

    // Branch B (Tab mode only): Auto Audio Ducking -> Speakers (default 12% when TTS speaks)
    if (mode === "tab") {
      duckGainNode = audioCtx.createGain();
      duckGainNode.gain.value = Number(el.rngOrigVol.value) / 100.0;
      sourceNode.connect(duckGainNode);
      duckGainNode.connect(audioCtx.destination);
    }
  };

  ws.onmessage = (event) => {
    const data = JSON.parse(event.data);
    if (data.type === "segment") {
      showBanner("");
      appendSegmentLog(data);
      enqueueTtsAudio(data.audio_b64, data.segment_id, data.audio_mime || "audio/wav");
    } else if (data.type === "live_audio") {
      showBanner("");
      enqueueLivePcmChunk(data.pcm_b64, data.sample_rate || 24000, data.latency_ms || 0);
    } else if (data.type === "live_transcript") {
      appendSegmentLog(data);
    } else if (data.type === "status" && data.code === "LIVE_E2E_READY") {
      el.badgeMt.textContent = "MT: gemini-4-live-translate";
      showBanner("");
    } else if (data.type === "warning" || data.type === "error") {
      showBanner(`⚠️ [${data.code}] ${data.message}`);
    }
  };

  ws.onclose = () => {
    stopCapture();
  };

  mediaStream.getAudioTracks()[0].onended = () => {
    stopCapture();
  };
}

function stopCapture() {
  if (scriptNode) {
    scriptNode.disconnect();
    scriptNode = null;
  }
  if (sourceNode) {
    sourceNode.disconnect();
    sourceNode = null;
  }
  if (muteGainNode) {
    muteGainNode.disconnect();
    muteGainNode = null;
  }
  if (duckGainNode) {
    duckGainNode.disconnect();
    duckGainNode = null;
  }
  if (liveOutCtx) {
    liveOutCtx.close().catch(() => {});
    liveOutCtx = null;
    liveNextPlayTime = 0;
  }
  activeCaptureMode = null;
  if (audioCtx) {
    audioCtx.close().catch(() => {});
    audioCtx = null;
  }
  if (mediaStream) {
    mediaStream.getTracks().forEach((t) => t.stop());
    mediaStream = null;
  }
  if (ws) {
    if (ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "flush" }));
      ws.close();
    }
    ws = null;
  }
  el.vuBar.style.width = "0%";
  el.badgeConn.textContent = "Đã dừng";
  el.badgeConn.className = "badge badge-off";
  el.btnTab.disabled = false;
  el.btnMic.disabled = false;
  el.btnStop.disabled = true;
}

// === Event Bindings ===
el.btnTab.addEventListener("click", () => startCapture("tab"));
el.btnMic.addEventListener("click", () => startCapture("mic"));
el.btnStop.addEventListener("click", () => stopCapture());
el.selSrcLang.addEventListener("change", sendConfig);
el.selTgtLang.addEventListener("change", () => {
  syncVoiceOptionsForTargetLang();
  sendConfig();
});
el.btnSwapLang.addEventListener("click", () => {
  const curSrc = el.selSrcLang.value;
  const curTgt = el.selTgtLang.value;
  el.selSrcLang.value = curTgt;
  el.selTgtLang.value = curSrc === "auto" ? "vi" : curSrc;
  syncVoiceOptionsForTargetLang();
  sendConfig();
});
el.selMode.addEventListener("change", () => {
  if (el.selMode.value === "live_e2e") {
    el.selVoice.value = "live:clone";
  } else if (el.selVoice.value === "live:clone") {
    el.selVoice.value = "gtts:auto";
  }
  sendConfig();
});
el.selDomain.addEventListener("change", sendConfig);
el.selVoice.addEventListener("change", sendConfig);
el.rngOrigVol.addEventListener("input", () => {
  el.lblOrigVol.textContent = `${el.rngOrigVol.value}%`;
  updateDuckingGain();
});
el.chkPacing.addEventListener("change", () => {
  sendConfig();
  updatePacingHUD();
});
el.btnReset.addEventListener("click", () => {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "reset" }));
  }
});

el.btnQuick.addEventListener("click", async () => {
  const text = el.txtQuick.value.trim();
  if (!text) return;
  el.btnQuick.disabled = true;
  el.btnQuick.textContent = "Đang dịch...";
  try {
    const res = await fetch("/api/test-text", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text,
        source_lang: el.selSrcLang.value,
        target_lang: el.selTgtLang.value,
        domain: el.selDomain.value,
        voice: el.selVoice.value,
        pacing_mode: "normal",
      }),
    });
    const data = await res.json();
    appendSegmentLog(data);
    enqueueTtsAudio(data.audio_b64, data.segment_id, data.audio_mime || "audio/wav");
  } catch (err) {
    showBanner(`Lỗi test nhanh: ${err.message}`);
  } finally {
    el.btnQuick.disabled = false;
    el.btnQuick.textContent = "Dịch & Đọc ngay";
  }
});

el.btnExport.addEventListener("click", () => {
  if (experimentRows.length === 0) {
    showBanner("Chưa có dữ liệu đoạn dịch nào để xuất CSV.");
    return;
  }
  const headers = Object.keys(experimentRows[0]);
  const csv = [
    headers.join(","),
    ...experimentRows.map((row) =>
      headers.map((h) => `"${String(row[h]).replaceAll('"', '""')}"`).join(",")
    ),
  ].join("\n");
  const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8;" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `cabin_metrics_${Date.now()}.csv`;
  a.click();
});

// Load server info on startup
async function initServerInfo() {
  try {
    const res = await fetch("/api/info");
    const info = await res.json();
    el.badgeAsr.textContent = `ASR: ${info.asr_model} (${info.asr_device})`;
    el.badgeMt.textContent = `MT: ${info.translator_backend}`;
    if (info.translator_backend === "free-fallback") {
      showBanner("ℹ️ Đang chạy chế độ dịch dự phòng không cần API key. Thêm GEMINI_API_KEY vào file .env để bật dịch Cabin hiểu ngữ cảnh & chuyên ngành (Gemini 3.5 Flash-Lite).");
    }
  } catch {
    el.badgeConn.textContent = "Server offline";
  }
}

initServerInfo();
