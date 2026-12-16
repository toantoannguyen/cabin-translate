package com.cabintranslate.app.audio

import android.annotation.SuppressLint
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.projection.MediaProjection
import android.os.Process
import android.util.Log
import kotlin.concurrent.thread
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Captures internal playback audio (16kHz PCM16 Mono) from ANY video player / browser
 * on Android 10+ (API 29+) using AudioPlaybackCapture API.
 *
 * Loopback / Echo Prevention:
 * - Only captures USAGE_MEDIA and USAGE_UNKNOWN
 * - Explicitly excludes our own app UID via .excludeUid(Process.myUid())
 *   so the Vietnamese TTS output played by AdaptivePacingPlayer is NEVER recaptured.
 */
class PlaybackAudioCapturer(
    private val mediaProjection: MediaProjection,
    private val captureOwnAppMedia: Boolean = false,
    private val onPcmChunk: (bytes: ByteArray, length: Int, vuPercent: Int) -> Unit,
    private val onError: (String) -> Unit,
) {
    companion object {
        private const val TAG = "PlaybackAudioCapturer"
        const val SAMPLE_RATE = 16000
        // 64ms low-latency chunk @ 16kHz * 2 bytes/sample = 2048 bytes
        const val CHUNK_BYTES = 2048
    }

    @Volatile
    private var running = false
    private var captureThread: Thread? = null
    private var audioRecord: AudioRecord? = null

    @SuppressLint("MissingPermission")
    fun start() {
        if (running) return
        try {
            // addMatchingUsage is an inclusive whitelist (captures ONLY USAGE_MEDIA,
            // automatically ignoring USAGE_ASSISTANCE_ACCESSIBILITY used by our TTS player).
            // Android forbids combining addMatchingUsage() and excludeUsage() together.
            val cfgBuilder = AudioPlaybackCaptureConfiguration.Builder(mediaProjection)
                .addMatchingUsage(AudioAttributes.USAGE_MEDIA)

            if (!captureOwnAppMedia) {
                // External apps mode (Chrome/YouTube/Coursera): also exclude our own UID
                cfgBuilder.addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
                cfgBuilder.excludeUid(Process.myUid())
            }
            val captureConfig = cfgBuilder.build()

            val audioFormat = AudioFormat.Builder()
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(SAMPLE_RATE)
                .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                .build()

            val minBuf = AudioRecord.getMinBufferSize(
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
            ).coerceAtLeast(CHUNK_BYTES * 2)

            val record = AudioRecord.Builder()
                .setAudioFormat(audioFormat)
                .setBufferSizeInBytes(minBuf * 2)
                .setAudioPlaybackCaptureConfig(captureConfig)
                .build()

            if (record.state != AudioRecord.STATE_INITIALIZED) {
                record.release()
                onError("Không thể khởi tạo AudioPlaybackCapture trên thiết bị này.")
                return
            }

            audioRecord = record
            running = true
            record.startRecording()
            Log.i(TAG, "AudioPlaybackCapture started (16kHz PCM16 mono, excludeUid=${Process.myUid()})")

            captureThread = thread(name = "cabin-audio-capture", isDaemon = true) {
                val buffer = ByteArray(CHUNK_BYTES)
                while (running) {
                    val read = record.read(buffer, 0, buffer.size)
                    if (read > 0) {
                        val vu = computeVuPercent(buffer, read)
                        onPcmChunk(buffer, read, vu)
                    } else if (read < 0) {
                        Log.w(TAG, "AudioRecord.read returned $read")
                        break
                    }
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start AudioPlaybackCapture", e)
            onError("Lỗi bắt âm thanh hệ thống: ${e.message}")
            stop()
        }
    }

    private fun computeVuPercent(pcm16: ByteArray, length: Int): Int {
        val sampleCount = length / 2
        if (sampleCount <= 0) return 0
        var sumSq = 0.0
        var i = 0
        while (i + 1 < length) {
            val lo = pcm16[i].toInt() and 0xFF
            val hi = pcm16[i + 1].toInt()
            val sample = ((hi shl 8) or lo).toShort().toDouble() / 32768.0
            sumSq += sample * sample
            i += 2
        }
        val rms = sqrt(sumSq / sampleCount)
        return min(100, (rms * 450.0).toInt())
    }

    fun stop() {
        running = false
        try {
            audioRecord?.stop()
        } catch (_: Exception) {
        }
        try {
            audioRecord?.release()
        } catch (_: Exception) {
        }
        audioRecord = null
        captureThread = null
        Log.i(TAG, "AudioPlaybackCapture stopped")
    }
}
