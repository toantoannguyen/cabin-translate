package com.cabintranslate.app.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.os.Handler
import android.os.Looper
import android.util.Base64
import android.util.Log
import java.util.concurrent.Executors

/**
 * Zero-Gap Real-Time 24kHz PCM16 Streaming AudioTrack Player for End-to-End
 * Gemini 4 Live Translate mode:
 * - Zero disk file I/O, zero MediaPlayer prepare gaps.
 * - Uses USAGE_ASSISTANCE_ACCESSIBILITY (excluded from AudioPlaybackCapture USAGE_MEDIA).
 * - Automatically ducks original video volume via AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK.
 */
class PcmStreamPlayer(
    private val context: Context,
) {
    companion object {
        private const val TAG = "PcmStreamPlayer"
        private const val SAMPLE_RATE = 24000
    }

    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private val mainHandler = Handler(Looper.getMainLooper())
    private val writeExecutor = Executors.newSingleThreadExecutor()

    private var audioTrack: AudioTrack? = null
    private var hasAudioFocus = false

    @Volatile
    var isMuted: Boolean = false
        set(value) {
            field = value
            try {
                audioTrack?.setVolume(if (value) 0f else 1f)
            } catch (_: Exception) {
            }
        }

    @Volatile
    var playbackSpeed: Float = 1.0f
        set(value) {
            field = value.coerceIn(0.90f, 1.50f)
            applyTrackSpeed(field)
        }

    private val audioAttributes: AudioAttributes = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_ASSISTANCE_ACCESSIBILITY)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
        .build()

    private val audioFocusRequest: AudioFocusRequest =
        AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            .setAudioAttributes(audioAttributes)
            .setWillPauseWhenDucked(false)
            .setOnAudioFocusChangeListener { /* Keep streaming live voice */ }
            .build()

    private val abandonFocusRunnable = Runnable {
        if (hasAudioFocus) {
            audioManager.abandonAudioFocusRequest(audioFocusRequest)
            hasAudioFocus = false
        }
    }

    private fun ensureTrack(): AudioTrack? {
        audioTrack?.let {
            if (it.state == AudioTrack.STATE_INITIALIZED) return it
        }
        try {
            val minBuf = AudioTrack.getMinBufferSize(
                SAMPLE_RATE,
                AudioFormat.CHANNEL_OUT_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
            ).coerceAtLeast(16384)

            val track = AudioTrack.Builder()
                .setAudioAttributes(audioAttributes)
                .setAudioFormat(
                    AudioFormat.Builder()
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(SAMPLE_RATE)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                        .build()
                )
                .setBufferSizeInBytes(minBuf * 3)
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()

            track.setVolume(if (isMuted) 0f else 1f)
            track.play()
            applyTrackSpeed(playbackSpeed, track)
            audioTrack = track
            return track
        } catch (e: Exception) {
            Log.e(TAG, "Failed to initialize 24kHz AudioTrack: ${e.message}")
            return null
        }
    }

    private fun applyTrackSpeed(speed: Float, targetTrack: AudioTrack? = audioTrack) {
        val track = targetTrack ?: return
        try {
            val params = track.playbackParams
            params.speed = speed
            params.pitch = 1.0f
            track.playbackParams = params
        } catch (_: Exception) {
        }
    }

    fun enqueuePcmBase64(pcmB64: String) {
        if (pcmB64.isBlank()) return
        writeExecutor.execute {
            try {
                val pcmBytes = Base64.decode(pcmB64, Base64.DEFAULT)
                if (pcmBytes.isEmpty()) return@execute

                mainHandler.post {
                    mainHandler.removeCallbacks(abandonFocusRunnable)
                    if (!hasAudioFocus) {
                        val res = audioManager.requestAudioFocus(audioFocusRequest)
                        hasAudioFocus = (res == AudioManager.AUDIOFOCUS_REQUEST_GRANTED)
                    }
                    // Restore original video volume cleanly if no new PCM chunk arrives for 1.6s
                    mainHandler.postDelayed(abandonFocusRunnable, 1600L)
                }

                val track = ensureTrack() ?: return@execute
                track.write(pcmBytes, 0, pcmBytes.size)
            } catch (e: Exception) {
                Log.w(TAG, "PCM write error: ${e.message}")
            }
        }
    }

    fun release() {
        mainHandler.removeCallbacks(abandonFocusRunnable)
        writeExecutor.execute {
            try {
                audioTrack?.pause()
                audioTrack?.flush()
                audioTrack?.release()
            } catch (_: Exception) {
            }
            audioTrack = null
        }
        mainHandler.post {
            if (hasAudioFocus) {
                audioManager.abandonAudioFocusRequest(audioFocusRequest)
                hasAudioFocus = false
            }
        }
    }
}
