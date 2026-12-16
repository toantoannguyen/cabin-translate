package com.cabintranslate.app.ui

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.view.inputmethod.EditorInfo
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.SeekBar
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AppCompatDelegate
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.cabintranslate.app.databinding.ActivityInAppBrowserBinding
import com.cabintranslate.app.model.CabinPrefs
import com.cabintranslate.app.model.CabinStateBus
import com.cabintranslate.app.service.CabinCaptureService
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch

/**
 * Dual-Mode Fallback & Share Intent Target (ACTION_SEND):
 * - Opens YouTube, TED, Coursera, Udemy, CNN, or ANY shared video URL inside the app.
 * - Immune to third-party app DRM AudioPlaybackCapture opt-outs.
 * - Includes direct JavaScript HTML5 <video> volume ducking slider for rock-solid thesis demos.
 */
class InAppBrowserActivity : AppCompatActivity() {

    private lateinit var binding: ActivityInAppBrowserBinding

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        val granted = results[Manifest.permission.RECORD_AUDIO]
            ?: (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED)
        if (granted) {
            launchCapturePrompt()
        } else {
            Toast.makeText(this, "Cần quyền RECORD_AUDIO để bắt âm thanh video!", Toast.LENGTH_LONG).show()
        }
    }

    private val mediaProjectionLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == Activity.RESULT_OK && result.data != null) {
            val svcIntent = Intent(this, CabinCaptureService::class.java).apply {
                action = CabinCaptureService.ACTION_START
                putExtra(CabinCaptureService.EXTRA_RESULT_CODE, result.resultCode)
                putExtra(CabinCaptureService.EXTRA_RESULT_DATA, result.data)
                putExtra(CabinCaptureService.EXTRA_CAPTURE_IN_APP, true)
            }
            ContextCompat.startForegroundService(this, svcIntent)
        } else {
            Toast.makeText(this, "Đã hủy bật dịch cabin.", Toast.LENGTH_SHORT).show()
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        val theme = CabinPrefs.load(this).themeMode
        AppCompatDelegate.setDefaultNightMode(
            if (theme == "light") AppCompatDelegate.MODE_NIGHT_NO else AppCompatDelegate.MODE_NIGHT_YES
        )
        super.onCreate(savedInstanceState)
        binding = ActivityInAppBrowserBinding.inflate(layoutInflater)
        setContentView(binding.root)

        val initialUrl = extractSharedUrl(intent) ?: "https://m.youtube.com"
        binding.etUrl.setText(initialUrl)

        binding.webView.apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            settings.mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
            webChromeClient = WebChromeClient()
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    if (!url.isNullOrBlank()) {
                        binding.etUrl.setText(url)
                    }
                    applyJsVideoVolume(binding.sbWebVideoVol.progress / 100f)
                }
            }
            loadUrl(initialUrl)
        }

        binding.btnGoUrl.setOnClickListener { loadFromAddressBar() }
        binding.etUrl.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_GO) {
                loadFromAddressBar()
                true
            } else false
        }

        binding.chipYoutube.setOnClickListener { openUrl("https://m.youtube.com") }
        binding.chipTed.setOnClickListener { openUrl("https://www.ted.com/talks") }

        binding.sbWebVideoVol.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(sb: SeekBar?, progress: Int, fromUser: Boolean) {
                binding.tvWebVolLabel.text = "Tiếng gốc: $progress%"
                applyJsVideoVolume(progress / 100f)
            }
            override fun onStartTrackingTouch(sb: SeekBar?) {}
            override fun onStopTrackingTouch(sb: SeekBar?) {}
        })

        binding.btnBrowserToggleCabin.setOnClickListener {
            if (CabinStateBus.state.value.isRunning) {
                startService(Intent(this, CabinCaptureService::class.java).apply {
                    action = CabinCaptureService.ACTION_STOP
                })
            } else {
                val missing = mutableListOf<String>()
                if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                    missing.add(Manifest.permission.RECORD_AUDIO)
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                    ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
                ) {
                    missing.add(Manifest.permission.POST_NOTIFICATIONS)
                }
                if (missing.isNotEmpty()) {
                    permissionLauncher.launch(missing.toTypedArray())
                } else {
                    launchCapturePrompt()
                }
            }
        }

        lifecycleScope.launch {
            CabinStateBus.state.collectLatest { st ->
                binding.btnBrowserToggleCabin.text = if (st.isRunning) "⏹ Dừng" else "🎙️ Dịch"
            }
        }
    }

    private fun launchCapturePrompt() {
        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val captureIntent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            mpm.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
        } else {
            mpm.createScreenCaptureIntent()
        }
        mediaProjectionLauncher.launch(captureIntent)
    }

    private fun extractSharedUrl(intent: Intent?): String? {
        if (intent?.action == Intent.ACTION_SEND && intent.type == "text/plain") {
            val shared = intent.getStringExtra(Intent.EXTRA_TEXT) ?: return null
            val match = Regex("""https?://\S+""").find(shared)
            return match?.value
        }
        return null
    }

    private fun loadFromAddressBar() {
        val raw = binding.etUrl.text.toString().trim()
        if (raw.isEmpty()) return
        val url = if (raw.startsWith("http://") || raw.startsWith("https://")) raw else "https://$raw"
        openUrl(url)
    }

    private fun openUrl(url: String) {
        binding.etUrl.setText(url)
        binding.webView.loadUrl(url)
    }

    private fun applyJsVideoVolume(vol: Float) {
        val clamped = vol.coerceIn(0f, 1f)
        val js = "document.querySelectorAll('video,audio').forEach(function(el){ el.volume = $clamped; });"
        binding.webView.evaluateJavascript(js, null)
    }

    override fun onDestroy() {
        binding.webView.destroy()
        super.onDestroy()
    }
}
