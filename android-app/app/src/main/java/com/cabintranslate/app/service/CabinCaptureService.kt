package com.cabintranslate.app.service

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.provider.Settings
import android.util.Log
import androidx.core.app.NotificationCompat
import com.cabintranslate.app.R
import com.cabintranslate.app.audio.AdaptivePacingPlayer
import com.cabintranslate.app.audio.PcmStreamPlayer
import com.cabintranslate.app.audio.PlaybackAudioCapturer
import com.cabintranslate.app.model.CabinPrefs
import com.cabintranslate.app.model.CabinStateBus
import com.cabintranslate.app.network.CabinWebSocketClient
import com.cabintranslate.app.overlay.FloatingOverlayController
import com.cabintranslate.app.ui.MainActivity

class CabinCaptureService : Service() {

    companion object {
        private const val TAG = "CabinCaptureService"
        private const val CHANNEL_ID = "cabin_translate_channel"
        private const val NOTIF_ID = 1001

        const val ACTION_START = "com.cabintranslate.app.ACTION_START"
        const val ACTION_STOP = "com.cabintranslate.app.ACTION_STOP"
        const val ACTION_UPDATE_CONFIG = "com.cabintranslate.app.ACTION_UPDATE_CONFIG"
        const val ACTION_REFRESH_THEME = "com.cabintranslate.app.ACTION_REFRESH_THEME"
        const val EXTRA_RESULT_CODE = "extra_result_code"
        const val EXTRA_RESULT_DATA = "extra_result_data"
        const val EXTRA_CAPTURE_IN_APP = "extra_capture_in_app"
    }

    private var mediaProjection: MediaProjection? = null
    private var capturer: PlaybackAudioCapturer? = null
    private var wsClient: CabinWebSocketClient? = null
    private var pacingPlayer: AdaptivePacingPlayer? = null
    private var pcmStreamPlayer: PcmStreamPlayer? = null
    private var overlayController: FloatingOverlayController? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var lastPacingModeSent = "normal"

    @Volatile
    private var isPaused = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopEverything()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_UPDATE_CONFIG -> {
                val cfg = CabinPrefs.load(this)
                pacingPlayer?.adaptivePacingEnabled = cfg.adaptivePacingEnabled
                pacingPlayer?.baseSpeed = cfg.baseSpeed
                pcmStreamPlayer?.playbackSpeed = if (cfg.mode == "live_e2e") 1.0f else cfg.baseSpeed
                CabinStateBus.update {
                    it.copy(
                        activeMode = cfg.mode,
                        activeSourceLang = cfg.sourceLang,
                        activeTargetLang = cfg.targetLang,
                    )
                }
                wsClient?.sendConfig(cfg)
                return START_STICKY
            }
            ACTION_REFRESH_THEME -> {
                overlayController?.refreshTheme()
                return START_STICKY
            }
            ACTION_START -> {
                val resultCode = intent.getIntExtra(EXTRA_RESULT_CODE, Activity.RESULT_CANCELED)
                val captureInApp = intent.getBooleanExtra(EXTRA_CAPTURE_IN_APP, false)
                @Suppress("DEPRECATION")
                val resultData: Intent? = intent.getParcelableExtra(EXTRA_RESULT_DATA)
                if (resultCode != Activity.RESULT_OK || resultData == null) {
                    CabinStateBus.update {
                        it.copy(isRunning = false, warningText = "Chưa được cấp quyền ghi âm hệ thống (MediaProjection).")
                    }
                    stopSelf()
                    return START_NOT_STICKY
                }
                startForegroundWithProjection(resultCode, resultData, captureInApp)
            }
        }
        return START_STICKY
    }

    private fun startForegroundWithProjection(
        resultCode: Int,
        resultData: Intent,
        captureInApp: Boolean,
    ) {
        createNotificationChannel()
        val notif = buildNotification()

        // Android 10-14+ requires startForeground with MEDIA_PROJECTION type BEFORE getMediaProjection()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else {
            startForeground(NOTIF_ID, notif)
        }

        val config = CabinPrefs.load(this)
        acquireLowLatencyWifiLock()
        CabinStateBus.update {
            it.copy(
                isRunning = true,
                isConnected = false,
                activeMode = config.mode,
                activeSourceLang = config.sourceLang,
                activeTargetLang = config.targetLang,
                statusText = "Đang kết nối...",
                warningText = "",
                segmentCount = 0,
            )
        }

        // 1. Setup Adaptive Pacing TTS Player + Auto Audio Ducking
        val player = AdaptivePacingPlayer(this) { speed, mode, queueSec ->
            CabinStateBus.update {
                it.copy(playbackSpeed = speed, pacingMode = mode, queueDurationSec = queueSec)
            }
            if (mode != lastPacingModeSent) {
                lastPacingModeSent = mode
                wsClient?.sendPacing(mode, queueSec)
            }
        }
        player.adaptivePacingEnabled = config.adaptivePacingEnabled
        player.baseSpeed = config.baseSpeed
        pacingPlayer = player

        // 1b. Setup 24kHz PCM Stream Player for End-to-End Gemini 4 Live Translate mode
        val livePcm = PcmStreamPlayer(this)
        pcmStreamPlayer = livePcm

        // 2. Setup Floating Overlay Widget if SYSTEM_ALERT_WINDOW is granted
        if (Settings.canDrawOverlays(this)) {
            overlayController = FloatingOverlayController(
                context = this,
                onTogglePause = {
                    isPaused = !isPaused
                    CabinStateBus.update {
                        it.copy(
                            isPaused = isPaused,
                            vuLevel = if (isPaused) 0 else it.vuLevel,
                            statusText = if (isPaused) {
                                "⏸️ Đã tạm dừng (chạm ▶ trên bong bóng nổi để dịch tiếp)"
                            } else {
                                "🟢 Đang dịch cabin trực tiếp"
                            },
                        )
                    }
                    isPaused
                },
                onToggleMute = {
                    val muted = !player.isMuted
                    player.isMuted = muted
                    livePcm.isMuted = muted
                    CabinStateBus.update { it.copy(isMuted = muted) }
                    muted
                },
                onQuickSwitchMode = {
                    val cur = CabinPrefs.load(this)
                    val nextMode = if (cur.mode == "live_e2e") "cascaded" else "live_e2e"
                    val nextVoice = if (nextMode == "live_e2e") "live:clone" else "gtts:auto"
                    val updated = cur.copy(mode = nextMode, voice = nextVoice)
                    CabinPrefs.save(this, updated)
                    CabinStateBus.update {
                        it.copy(
                            activeMode = updated.mode,
                            lastTargetText = if (nextMode == "live_e2e") {
                                "🎭 Đã chuyển sang End-to-End Cảm xúc..."
                            } else {
                                "⚡ Đã chuyển sang Pipeline 3 tầng..."
                            },
                        )
                    }
                    wsClient?.sendConfig(updated)
                },
                onQuickSwapLang = {
                    val cur = CabinPrefs.load(this)
                    val newSrc = cur.targetLang
                    val newTgt = if (cur.sourceLang == "auto") "vi" else cur.sourceLang
                    val updated = cur.copy(sourceLang = newSrc, targetLang = newTgt)
                    CabinPrefs.save(this, updated)
                    CabinStateBus.update {
                        it.copy(
                            activeSourceLang = updated.sourceLang,
                            activeTargetLang = updated.targetLang,
                        )
                    }
                    wsClient?.sendConfig(updated)
                },
                onStopRequested = {
                    stopEverything()
                    stopSelf()
                },
            ).also { it.show() }
        }

        // 3. Obtain MediaProjection
        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val projection = mpm.getMediaProjection(resultCode, resultData)
        if (projection == null) {
            CabinStateBus.update {
                it.copy(isRunning = false, warningText = "Không lấy được MediaProjection.")
            }
            stopEverything()
            stopSelf()
            return
        }
        mediaProjection = projection
        projection.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                Log.i(TAG, "MediaProjection stopped by OS")
                stopEverything()
                stopSelf()
            }
        }, null)

        // 4. Connect Full-Duplex WebSocket to Laptop Backend
        val ws = CabinWebSocketClient(
            onConnected = {
                CabinStateBus.update {
                    it.copy(
                        isConnected = true,
                        statusText = "🟢 Đang dịch cabin trực tiếp (${config.sourceLang} → ${config.targetLang})",
                        warningText = "",
                    )
                }
                // Start AudioPlaybackCapture once WebSocket is ready
                val audioCap = PlaybackAudioCapturer(
                    mediaProjection = projection,
                    captureOwnAppMedia = captureInApp,
                    onPcmChunk = { bytes, len, vu ->
                        if (!isPaused) {
                            wsClient?.sendAudioChunk(bytes, len)
                            CabinStateBus.update { it.copy(vuLevel = vu) }
                        }
                    },
                    onError = { err ->
                        CabinStateBus.update { it.copy(warningText = err) }
                    },
                )
                capturer = audioCap
                audioCap.start()
            },
            onSegment = { seg ->
                CabinStateBus.update {
                    it.copy(
                        warningText = "",
                        lastSourceText = seg.sourceText,
                        lastTargetText = seg.targetText,
                        lastAsrMs = seg.asrMs,
                        lastTranslateMs = seg.translateMs,
                        lastTtsMs = seg.ttsMs,
                        lastTotalMs = seg.totalMs,
                        lastVoiceUsed = seg.ttsVoiceUsed,
                        segmentCount = it.segmentCount + 1,
                    )
                }
                player.enqueueBase64(seg.audioB64, seg.audioMime, seg.segmentId)
            },
            onLiveAudio = { pcmB64, _, latencyMs ->
                if (!isPaused) {
                    livePcm.enqueuePcmBase64(pcmB64)
                    if (latencyMs > 0) {
                        CabinStateBus.update { it.copy(warningText = "", lastTotalMs = latencyMs) }
                    }
                }
            },
            onLiveTranscript = { seg ->
                CabinStateBus.update {
                    it.copy(
                        warningText = "",
                        lastSourceText = seg.sourceText,
                        lastTargetText = seg.targetText,
                        lastAsrMs = 0.0,
                        lastTranslateMs = seg.translateMs,
                        lastTtsMs = 0.0,
                        lastTotalMs = seg.totalMs,
                        lastVoiceUsed = seg.ttsVoiceUsed,
                        segmentCount = it.segmentCount + 1,
                    )
                }
            },
            onWarning = { code, msg ->
                CabinStateBus.update { it.copy(warningText = "⚠️ [$code] $msg") }
            },
            onDisconnected = { reason ->
                CabinStateBus.update {
                    it.copy(isConnected = false, statusText = reason)
                }
            },
        )
        wsClient = ws
        ws.connect(config)
    }

    private fun stopEverything() {
        isPaused = false
        capturer?.stop()
        capturer = null

        wsClient?.disconnect()
        wsClient = null

        pacingPlayer?.release()
        pacingPlayer = null

        pcmStreamPlayer?.release()
        pcmStreamPlayer = null

        overlayController?.hide()
        overlayController = null

        try {
            mediaProjection?.stop()
        } catch (_: Exception) {
        }
        mediaProjection = null

        releaseWifiLock()
        CabinStateBus.resetSession()
        stopForeground(STOP_FOREGROUND_REMOVE)
    }

    private fun acquireLowLatencyWifiLock() {
        try {
            val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            val lock = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "CabinTranslate:LowLatency")
            lock.setReferenceCounted(false)
            lock.acquire()
            wifiLock = lock
            Log.i(TAG, "Acquired WIFI_MODE_FULL_LOW_LATENCY lock")
        } catch (e: Exception) {
            Log.w(TAG, "Could not acquire low-latency Wi-Fi lock: ${e.message}")
        }
    }

    private fun releaseWifiLock() {
        try {
            wifiLock?.let { if (it.isHeld) it.release() }
        } catch (_: Exception) {
        }
        wifiLock = null
    }

    override fun onDestroy() {
        stopEverything()
        super.onDestroy()
    }

    private fun createNotificationChannel() {
        val channel = NotificationChannel(
            CHANNEL_ID,
            getString(R.string.notif_channel_name),
            NotificationManager.IMPORTANCE_LOW,
        )
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(channel)
    }

    private fun buildNotification(): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE,
        )
        val stopIntent = PendingIntent.getService(
            this,
            1,
            Intent(this, CabinCaptureService::class.java).apply { action = ACTION_STOP },
            PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle(getString(R.string.notif_running_title))
            .setContentText(getString(R.string.notif_running_text))
            .setOngoing(true)
            .setContentIntent(openIntent)
            .addAction(android.R.drawable.ic_media_pause, "Dừng", stopIntent)
            .build()
    }
}
