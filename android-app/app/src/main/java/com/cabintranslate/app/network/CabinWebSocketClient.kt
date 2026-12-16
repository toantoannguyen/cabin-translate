package com.cabintranslate.app.network

import android.util.Log
import com.cabintranslate.app.model.CabinConfig
import com.cabintranslate.app.model.CabinSegment
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.util.concurrent.TimeUnit

class CabinWebSocketClient(
    private val onConnected: () -> Unit,
    private val onSegment: (CabinSegment) -> Unit,
    private val onLiveAudio: (pcmB64: String, sampleRate: Int, latencyMs: Double) -> Unit,
    private val onLiveTranscript: (CabinSegment) -> Unit,
    private val onWarning: (code: String, message: String) -> Unit,
    private val onDisconnected: (reason: String) -> Unit,
) {
    companion object {
        private const val TAG = "CabinWS"
    }

    private val client = OkHttpClient.Builder()
        .connectTimeout(6, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS) // Full-duplex streaming
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var webSocket: WebSocket? = null

    @Volatile
    private var isOpen = false

    fun connect(config: CabinConfig) {
        disconnect()
        val url = config.buildWebSocketUrl()
        Log.i(TAG, "Connecting WebSocket to $url")
        val request = Request.Builder().url(url).build()

        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(ws: WebSocket, response: Response) {
                isOpen = true
                sendConfig(config)
                onConnected()
            }

            override fun onMessage(ws: WebSocket, text: String) {
                try {
                    val json = JSONObject(text)
                    when (json.optString("type")) {
                        "segment" -> {
                            val metrics = json.optJSONObject("metrics")
                            val seg = CabinSegment(
                                segmentId = json.optInt("segment_id"),
                                sourceLang = json.optString("source_lang", "en"),
                                targetLang = json.optString("target_lang", "vi"),
                                sourceText = json.optString("source_en"),
                                targetText = json.optString("target_vi"),
                                audioB64 = json.optString("audio_b64"),
                                audioMime = json.optString("audio_mime", "audio/mpeg"),
                                pacingModeUsed = json.optString("pacing_mode_used", "normal"),
                                translatorBackend = json.optString("translator_backend", "gemini"),
                                ttsVoiceUsed = json.optString("tts_voice_used", "gtts:vi"),
                                asrMs = metrics?.optDouble("asr_ms", 0.0) ?: 0.0,
                                translateMs = metrics?.optDouble("translate_ms", 0.0) ?: 0.0,
                                ttsMs = metrics?.optDouble("tts_ms", 0.0) ?: 0.0,
                                totalMs = metrics?.optDouble("total_ms", 0.0) ?: 0.0,
                            )
                            onSegment(seg)
                        }
                        "live_audio" -> {
                            val pcmB64 = json.optString("pcm_b64")
                            val sr = json.optInt("sample_rate", 24000)
                            val lat = json.optDouble("latency_ms", 0.0)
                            if (pcmB64.isNotBlank()) {
                                onLiveAudio(pcmB64, sr, lat)
                            }
                        }
                        "live_transcript" -> {
                            val metrics = json.optJSONObject("metrics")
                            val seg = CabinSegment(
                                segmentId = json.optInt("segment_id"),
                                sourceLang = json.optString("source_lang", "auto"),
                                targetLang = json.optString("target_lang", "vi"),
                                sourceText = json.optString("source_en"),
                                targetText = json.optString("target_vi"),
                                audioB64 = "",
                                audioMime = "audio/pcm",
                                pacingModeUsed = "live_e2e",
                                translatorBackend = json.optString("translator_backend", "gemini-4-live-translate"),
                                ttsVoiceUsed = json.optString("tts_voice_used", "live:clone"),
                                asrMs = 0.0,
                                translateMs = metrics?.optDouble("translate_ms", 0.0) ?: 0.0,
                                ttsMs = 0.0,
                                totalMs = metrics?.optDouble("total_ms", 0.0) ?: 0.0,
                            )
                            onLiveTranscript(seg)
                        }
                        "warning", "error" -> {
                            onWarning(
                                json.optString("code", "WARN"),
                                json.optString("message", "Lỗi kết nối xử lý."),
                            )
                        }
                    }
                } catch (e: Exception) {
                    Log.w(TAG, "Failed to parse server event: ${e.message}")
                }
            }

            override fun onFailure(ws: WebSocket, t: Throwable, response: Response?) {
                isOpen = false
                val msg = t.message ?: "Mất kết nối tới Backend Server"
                Log.e(TAG, "WebSocket failure: $msg", t)
                onDisconnected("Lỗi kết nối: $msg")
            }

            override fun onClosed(ws: WebSocket, code: Int, reason: String) {
                isOpen = false
                onDisconnected("Đã đóng kết nối ($code)")
            }
        })
    }

    fun sendConfig(config: CabinConfig) {
        if (!isOpen) return
        val payload = JSONObject().apply {
            put("type", "config")
            put("mode", config.mode)
            put("source_lang", config.sourceLang)
            put("target_lang", config.targetLang)
            put("domain", config.domain)
            put("voice", config.voice)
            put("adaptive_pacing_enabled", config.adaptivePacingEnabled)
        }
        webSocket?.send(payload.toString())
    }

    fun sendPacing(pacingMode: String, queueDurationSec: Float) {
        if (!isOpen) return
        val payload = JSONObject().apply {
            put("type", "pacing")
            put("pacing_mode", pacingMode)
            put("queue_duration_sec", queueDurationSec.toDouble())
        }
        webSocket?.send(payload.toString())
    }

    fun sendAudioChunk(pcmBytes: ByteArray, length: Int) {
        if (!isOpen || length <= 0) return
        webSocket?.send(pcmBytes.toByteString(0, length))
    }

    fun disconnect() {
        isOpen = false
        try {
            webSocket?.send("""{"type":"flush"}""")
            webSocket?.close(1000, "Client stopped")
        } catch (_: Exception) {
        }
        webSocket = null
    }
}
