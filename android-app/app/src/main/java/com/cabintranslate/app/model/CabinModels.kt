package com.cabintranslate.app.model

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

const val DEFAULT_CLOUD_SERVER = "https://cabin-translate-backend.onrender.com"

data class CabinConfig(
    val serverHost: String = DEFAULT_CLOUD_SERVER,
    val mode: String = "live_e2e", // "live_e2e" (Gemini 4 Live Translate expressive) | "cascaded" (3-stage free)
    val sourceLang: String = "en",
    val targetLang: String = "vi",
    val domain: String = "general",
    val voice: String = "live:clone",
    val baseSpeed: Float = 1.15f,
    val adaptivePacingEnabled: Boolean = true,
    val showOverlay: Boolean = true,
    val showTelemetry: Boolean = false,
    val themeMode: String = "dark", // "dark" | "light"
) {
    fun buildWebSocketUrl(): String {
        val raw = serverHost.trim().trimEnd('/')
        val secure = raw.startsWith("https://", ignoreCase = true) || raw.startsWith("wss://", ignoreCase = true)
        val clean = raw
            .removePrefix("http://")
            .removePrefix("https://")
            .removePrefix("ws://")
            .removePrefix("wss://")
            .removeSuffix("/ws/cabin")
            .trimEnd('/')
        val scheme = if (secure) "wss" else "ws"
        return "$scheme://$clean/ws/cabin"
    }

    fun buildHealthUrl(): String {
        val raw = serverHost.trim().trimEnd('/')
        val secure = raw.startsWith("https://", ignoreCase = true) || raw.startsWith("wss://", ignoreCase = true)
        val clean = raw
            .removePrefix("http://")
            .removePrefix("https://")
            .removePrefix("ws://")
            .removePrefix("wss://")
            .removeSuffix("/ws/cabin")
            .trimEnd('/')
        val scheme = if (secure) "https" else "http"
        return "$scheme://$clean/health"
    }
}

data class CabinSegment(
    val segmentId: Int,
    val sourceLang: String,
    val targetLang: String,
    val sourceText: String,
    val targetText: String,
    val audioB64: String,
    val audioMime: String,
    val pacingModeUsed: String,
    val translatorBackend: String,
    val ttsVoiceUsed: String,
    val asrMs: Double,
    val translateMs: Double,
    val ttsMs: Double,
    val totalMs: Double,
)

data class CabinUiState(
    val isRunning: Boolean = false,
    val isPaused: Boolean = false,
    val isConnected: Boolean = false,
    val isMuted: Boolean = false,
    val isOverlayVisible: Boolean = false,
    val activeMode: String = "live_e2e",
    val activeSourceLang: String = "en",
    val activeTargetLang: String = "vi",
    val statusText: String = "Sẵn sàng dịch video trực tiếp.",
    val warningText: String = "",
    val vuLevel: Int = 0,
    val queueDurationSec: Float = 0f,
    val playbackSpeed: Float = 1.0f,
    val pacingMode: String = "normal",
    val lastSourceText: String = "",
    val lastTargetText: String = "",
    val lastAsrMs: Double = 0.0,
    val lastTranslateMs: Double = 0.0,
    val lastTtsMs: Double = 0.0,
    val lastTotalMs: Double = 0.0,
    val lastVoiceUsed: String = "",
    val segmentCount: Int = 0,
)

object CabinStateBus {
    private val _state = MutableStateFlow(CabinUiState())
    val state: StateFlow<CabinUiState> = _state.asStateFlow()

    fun update(transform: (CabinUiState) -> CabinUiState) {
        _state.update(transform)
    }

    fun resetSession() {
        _state.value = CabinUiState(statusText = "Đã dừng Dịch Cabin.")
    }
}

object CabinPrefs {
    private const val PREF_NAME = "cabin_translate_prefs"

    fun load(context: Context): CabinConfig {
        val sp = context.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE)
        return CabinConfig(
            // Always connect to the built-in 24/7 Cloud Backend (zero user configuration required)
            serverHost = DEFAULT_CLOUD_SERVER,
            mode = sp.getString("mode", "live_e2e") ?: "live_e2e",
            sourceLang = sp.getString("sourceLang", "en") ?: "en",
            targetLang = sp.getString("targetLang", "vi") ?: "vi",
            domain = sp.getString("domain", "general") ?: "general",
            voice = sp.getString("voice", "live:clone") ?: "live:clone",
            baseSpeed = sp.getFloat("baseSpeed", 1.15f).coerceIn(0.90f, 1.50f),
            adaptivePacingEnabled = sp.getBoolean("adaptivePacingEnabled", true),
            showOverlay = sp.getBoolean("showOverlay", true),
            showTelemetry = sp.getBoolean("showTelemetry", false),
            themeMode = sp.getString("themeMode", "dark") ?: "dark",
        )
    }

    fun save(context: Context, config: CabinConfig) {
        context.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE).edit()
            .putString("mode", config.mode)
            .putString("sourceLang", config.sourceLang)
            .putString("targetLang", config.targetLang)
            .putString("domain", config.domain)
            .putString("voice", config.voice)
            .putFloat("baseSpeed", config.baseSpeed)
            .putBoolean("adaptivePacingEnabled", config.adaptivePacingEnabled)
            .putBoolean("showOverlay", config.showOverlay)
            .putBoolean("showTelemetry", config.showTelemetry)
            .putString("themeMode", config.themeMode)
            .apply()
    }
}
