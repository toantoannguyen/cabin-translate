package com.cabintranslate.app.ui

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.LayoutInflater
import android.view.View
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.SeekBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AppCompatDelegate
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.cabintranslate.app.R
import com.cabintranslate.app.databinding.ActivityMainBinding
import com.cabintranslate.app.model.CabinConfig
import com.cabintranslate.app.model.CabinPrefs
import com.cabintranslate.app.model.CabinStateBus
import com.cabintranslate.app.service.CabinCaptureService
import com.google.android.material.button.MaterialButton
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.materialswitch.MaterialSwitch
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.util.Locale
import java.util.concurrent.TimeUnit

class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private var suppressSpinnerCallbacks = true

    private var currentServerHost: String = "192.168.1.102:8000"
    private var currentMode: String = "live_e2e"
    private var currentThemeMode: String = "dark"
    private var showTelemetry: Boolean = false

    private val sourceLangCodes = listOf("en", "vi", "zh", "ja", "ko", "auto")
    private val sourceLangLabels = listOf(
        "🇬🇧 Tiếng Anh",
        "🇻🇳 Tiếng Việt",
        "🇨🇳 Tiếng Trung",
        "🇯🇵 Tiếng Nhật",
        "🇰🇷 Tiếng Hàn",
        "🌐 Tự nhận diện",
    )

    private val targetLangCodes = listOf("vi", "en", "zh", "ja", "ko")
    private val targetLangLabels = listOf(
        "🇻🇳 Tiếng Việt",
        "🇬🇧 Tiếng Anh",
        "🇨🇳 Tiếng Trung",
        "🇯🇵 Tiếng Nhật",
        "🇰🇷 Tiếng Hàn",
    )

    private val voiceCodes = listOf(
        "live:clone",
        "gtts:auto",
        "gemini:Kore",
        "gemini:Aoede",
        "gemini:Puck",
        "gemini:Charon",
        "piper:vais1000",
        "piper:vivos:8",
    )
    private val voiceLabels = listOf(
        "🎭 Nhân bản giọng & cảm xúc gốc (End-to-End)",
        "⭐ Giọng tiêu chuẩn (Ổn định, mượt)",
        "🎙️ Nữ truyền cảm (Studio)",
        "🎙️ Nữ ấm áp (Studio)",
        "🎙️ Nam trẻ trung (Studio)",
        "🎙️ Nam trầm (Studio)",
        "⚡ Nữ Offline (Không cần mạng)",
        "⚡ Nam Trầm Offline",
    )

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        val audioGranted = results[Manifest.permission.RECORD_AUDIO]
            ?: (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED)
        if (audioGranted) {
            continueStartFlow()
        } else {
            Toast.makeText(this, "Cần cấp quyền âm thanh để bắt tiếng video!", Toast.LENGTH_LONG).show()
        }
    }

    private val overlayPermLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) {
        continueStartFlow()
    }

    private val mediaProjectionLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == Activity.RESULT_OK && result.data != null) {
            saveCurrentConfig()
            val svcIntent = Intent(this, CabinCaptureService::class.java).apply {
                action = CabinCaptureService.ACTION_START
                putExtra(CabinCaptureService.EXTRA_RESULT_CODE, result.resultCode)
                putExtra(CabinCaptureService.EXTRA_RESULT_DATA, result.data)
            }
            ContextCompat.startForegroundService(this, svcIntent)
            Toast.makeText(
                this,
                "Đã bật Dịch Cabin! Mở YouTube hoặc trình duyệt để nghe thuyết minh.",
                Toast.LENGTH_LONG,
            ).show()
            moveTaskToBack(true)
        } else {
            Toast.makeText(this, "Bạn đã hủy bật Dịch Cabin.", Toast.LENGTH_SHORT).show()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        val savedCfg = CabinPrefs.load(this)
        currentThemeMode = savedCfg.themeMode
        applyNightMode(currentThemeMode)

        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        setupSpinners()
        loadSavedConfig()
        bindActions()
        observeServiceState()
    }

    override fun onResume() {
        super.onResume()
        // Sync UI in case user switched mode or swapped languages from the Floating Overlay
        loadSavedConfig()
    }

    private fun applyNightMode(themeMode: String) {
        val target = if (themeMode == "light") {
            AppCompatDelegate.MODE_NIGHT_NO
        } else {
            AppCompatDelegate.MODE_NIGHT_YES
        }
        if (AppCompatDelegate.getDefaultNightMode() != target) {
            AppCompatDelegate.setDefaultNightMode(target)
        }
    }

    private fun setupSpinners() {
        fun bindSpinner(spinner: android.widget.Spinner, labels: List<String>) {
            val adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, labels)
            spinner.adapter = adapter
            spinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) {
                    if (!suppressSpinnerCallbacks) {
                        saveCurrentConfig()
                        pushLiveConfigIfRunning()
                    }
                }
                override fun onNothingSelected(parent: AdapterView<*>?) {}
            }
        }
        bindSpinner(binding.spSourceLang, sourceLangLabels)
        bindSpinner(binding.spTargetLang, targetLangLabels)
        bindSpinner(binding.spVoice, voiceLabels)
    }

    private fun loadSavedConfig() {
        suppressSpinnerCallbacks = true
        val cfg = CabinPrefs.load(this)
        currentServerHost = cfg.serverHost
        currentMode = cfg.mode
        currentThemeMode = cfg.themeMode
        showTelemetry = cfg.showTelemetry

        binding.btnToggleTheme.text = if (currentThemeMode == "light") "🌙" else "☀️"
        binding.spSourceLang.setSelection(sourceLangCodes.indexOf(cfg.sourceLang).coerceAtLeast(0))
        binding.spTargetLang.setSelection(targetLangCodes.indexOf(cfg.targetLang).coerceAtLeast(0))
        binding.spVoice.setSelection(voiceCodes.indexOf(cfg.voice).coerceAtLeast(0))
        val speedProgress = ((cfg.baseSpeed - 0.90f) * 100f).toInt().coerceIn(0, 60)
        binding.sbBaseSpeed.progress = speedProgress
        binding.tvBaseSpeedLabel.text = String.format(Locale.US, "%.2fx", cfg.baseSpeed)
        binding.swAdaptivePacing.isChecked = cfg.adaptivePacingEnabled
        binding.tvMetrics.visibility = if (showTelemetry) View.VISIBLE else View.GONE
        updateModeButtonsUi()
        suppressSpinnerCallbacks = false
    }

    private fun updateModeButtonsUi() {
        val activeBg = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.chip_active_bg))
        val activeText = ContextCompat.getColor(this, R.color.chip_active_text)
        val idleBg = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.surface_deep))
        val idleText = ContextCompat.getColor(this, R.color.text_muted)

        val isE2E = currentMode == "live_e2e"
        binding.btnModeE2E.backgroundTintList = if (isE2E) activeBg else idleBg
        binding.btnModeE2E.setTextColor(if (isE2E) activeText else idleText)

        binding.btnModeCascaded.backgroundTintList = if (!isE2E) activeBg else idleBg
        binding.btnModeCascaded.setTextColor(if (!isE2E) activeText else idleText)
    }

    private fun selectMode(newMode: String) {
        if (currentMode == newMode) return
        currentMode = newMode
        val curVoice = voiceCodes[binding.spVoice.selectedItemPosition]
        suppressSpinnerCallbacks = true
        if (newMode == "live_e2e" && !curVoice.startsWith("live:") && !curVoice.startsWith("gemini:")) {
            binding.spVoice.setSelection(voiceCodes.indexOf("live:clone"))
        } else if (newMode == "cascaded" && curVoice == "live:clone") {
            binding.spVoice.setSelection(voiceCodes.indexOf("gtts:auto"))
        }
        suppressSpinnerCallbacks = false
        updateModeButtonsUi()
        saveCurrentConfig()
        pushLiveConfigIfRunning()
    }

    private fun readConfigFromUi(): CabinConfig = CabinConfig(
        serverHost = currentServerHost.trim().ifBlank { "192.168.1.102:8000" },
        mode = currentMode,
        sourceLang = sourceLangCodes[binding.spSourceLang.selectedItemPosition],
        targetLang = targetLangCodes[binding.spTargetLang.selectedItemPosition],
        domain = "general",
        voice = voiceCodes[binding.spVoice.selectedItemPosition],
        baseSpeed = (0.90f + binding.sbBaseSpeed.progress / 100f).coerceIn(0.90f, 1.50f),
        adaptivePacingEnabled = binding.swAdaptivePacing.isChecked,
        showTelemetry = showTelemetry,
        themeMode = currentThemeMode,
    )

    private fun saveCurrentConfig() {
        CabinPrefs.save(this, readConfigFromUi())
    }

    private fun pushLiveConfigIfRunning() {
        if (CabinStateBus.state.value.isRunning) {
            startService(Intent(this, CabinCaptureService::class.java).apply {
                action = CabinCaptureService.ACTION_UPDATE_CONFIG
            })
        }
    }

    private fun bindActions() {
        // 1-Tap Light Mode / Dark Mode Toggle
        binding.btnToggleTheme.setOnClickListener {
            currentThemeMode = if (currentThemeMode == "light") "dark" else "light"
            saveCurrentConfig()
            if (CabinStateBus.state.value.isRunning) {
                startService(Intent(this, CabinCaptureService::class.java).apply {
                    action = CabinCaptureService.ACTION_REFRESH_THEME
                })
            }
            applyNightMode(currentThemeMode)
        }

        binding.btnOpenSettings.setOnClickListener {
            showAdvancedSettingsDialog()
        }

        // 1-Tap Quick Mode Switch Pills
        binding.btnModeE2E.setOnClickListener { selectMode("live_e2e") }
        binding.btnModeCascaded.setOnClickListener { selectMode("cascaded") }

        binding.btnSwapLang.setOnClickListener {
            val curSrc = sourceLangCodes[binding.spSourceLang.selectedItemPosition]
            val curTgt = targetLangCodes[binding.spTargetLang.selectedItemPosition]
            val newSrcIdx = sourceLangCodes.indexOf(curTgt).coerceAtLeast(0)
            val newTgtCode = if (curSrc == "auto") "vi" else curSrc
            val newTgtIdx = targetLangCodes.indexOf(newTgtCode).coerceAtLeast(0)
            suppressSpinnerCallbacks = true
            binding.spSourceLang.setSelection(newSrcIdx)
            binding.spTargetLang.setSelection(newTgtIdx)
            suppressSpinnerCallbacks = false
            saveCurrentConfig()
            pushLiveConfigIfRunning()
        }

        binding.sbBaseSpeed.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(sb: SeekBar?, progress: Int, fromUser: Boolean) {
                val spd = 0.90f + progress / 100f
                binding.tvBaseSpeedLabel.text = String.format(Locale.US, "%.2fx", spd)
                if (fromUser) {
                    saveCurrentConfig()
                    pushLiveConfigIfRunning()
                }
            }
            override fun onStartTrackingTouch(sb: SeekBar?) {}
            override fun onStopTrackingTouch(sb: SeekBar?) {}
        })

        binding.swAdaptivePacing.setOnCheckedChangeListener { _, _ ->
            saveCurrentConfig()
            pushLiveConfigIfRunning()
        }

        binding.btnToggleCabin.setOnClickListener {
            if (CabinStateBus.state.value.isRunning) {
                startService(Intent(this, CabinCaptureService::class.java).apply {
                    action = CabinCaptureService.ACTION_STOP
                })
            } else {
                saveCurrentConfig()
                ensurePermissionsAndStart()
            }
        }
    }

    private fun showAdvancedSettingsDialog() {
        val dialogView = LayoutInflater.from(this).inflate(R.layout.dialog_server_settings, null)
        val etHost = dialogView.findViewById<EditText>(R.id.etDialogServerHost)
        val btnTest = dialogView.findViewById<MaterialButton>(R.id.btnDialogTestServer)
        val tvResult = dialogView.findViewById<TextView>(R.id.tvDialogTestResult)
        val swTelemetry = dialogView.findViewById<MaterialSwitch>(R.id.swDialogTelemetry)
        val btnDialogBrowser = dialogView.findViewById<MaterialButton>(R.id.btnDialogOpenBrowser)

        etHost.setText(currentServerHost)
        swTelemetry.isChecked = showTelemetry

        btnTest.setOnClickListener {
            val testCfg = readConfigFromUi().copy(serverHost = etHost.text.toString().trim())
            val url = testCfg.buildHealthUrl()
            tvResult.text = "Đang kiểm tra..."
            lifecycleScope.launch {
                val msg = withContext(Dispatchers.IO) {
                    try {
                        val client = OkHttpClient.Builder()
                            .connectTimeout(4, TimeUnit.SECONDS)
                            .readTimeout(4, TimeUnit.SECONDS)
                            .build()
                        val resp = client.newCall(Request.Builder().url(url).build()).execute()
                        val body = resp.body?.string().orEmpty()
                        if (resp.isSuccessful) {
                            val j = JSONObject(body)
                            "✅ OK (${j.optString("asr_device")})"
                        } else {
                            "⚠️ Lỗi HTTP ${resp.code}"
                        }
                    } catch (e: Exception) {
                        "❌ Không kết nối được"
                    }
                }
                tvResult.text = msg
            }
        }

        val dialog = MaterialAlertDialogBuilder(this)
            .setTitle("⚙️ Cài đặt nâng cao")
            .setView(dialogView)
            .setNegativeButton("Hủy", null)
            .setPositiveButton("Lưu") { _, _ ->
                currentServerHost = etHost.text.toString().trim().ifBlank { currentServerHost }
                showTelemetry = swTelemetry.isChecked
                binding.tvMetrics.visibility = if (showTelemetry) View.VISIBLE else View.GONE
                saveCurrentConfig()
                pushLiveConfigIfRunning()
                Toast.makeText(this, "Đã lưu cài đặt.", Toast.LENGTH_SHORT).show()
            }
            .create()

        btnDialogBrowser.setOnClickListener {
            dialog.dismiss()
            saveCurrentConfig()
            startActivity(Intent(this, InAppBrowserActivity::class.java))
        }
        dialog.show()
    }

    private fun ensurePermissionsAndStart() {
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
            return
        }
        continueStartFlow()
    }

    private fun continueStartFlow() {
        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(
                this,
                "Vui lòng bật quyền 'Hiển thị trên ứng dụng khác' cho Cabin Translate.",
                Toast.LENGTH_LONG,
            ).show()
            val intent = Intent(
                Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:$packageName"),
            )
            overlayPermLauncher.launch(intent)
            return
        }

        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val captureIntent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            mpm.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
        } else {
            mpm.createScreenCaptureIntent()
        }
        mediaProjectionLauncher.launch(captureIntent)
    }

    private fun observeServiceState() {
        lifecycleScope.launch {
            CabinStateBus.state.collectLatest { st ->
                if (st.isRunning) {
                    binding.btnToggleCabin.text = "⏹ Dừng Dịch Cabin"
                    binding.btnToggleCabin.backgroundTintList = ColorStateList.valueOf(
                        ContextCompat.getColor(this@MainActivity, R.color.accent_red)
                    )
                    if (st.activeMode != currentMode) {
                        currentMode = st.activeMode
                        updateModeButtonsUi()
                    }
                } else {
                    binding.btnToggleCabin.text = "🎙️ Bắt đầu Dịch Cabin"
                    binding.btnToggleCabin.backgroundTintList = ColorStateList.valueOf(
                        ContextCompat.getColor(this@MainActivity, R.color.accent_blue)
                    )
                }

                binding.tvStatusPill.text = when {
                    st.isPaused -> "● Đang tạm dừng"
                    st.isConnected -> "● Đang thuyết minh trực tiếp"
                    st.isRunning -> "● Đang kết nối..."
                    else -> "● Sẵn sàng dịch video trực tiếp"
                }

                if (st.warningText.isNotBlank()) {
                    binding.tvWarningBanner.visibility = View.VISIBLE
                    binding.tvWarningBanner.text = st.warningText
                } else {
                    binding.tvWarningBanner.visibility = View.GONE
                }

                binding.pbAudioVu.progress = st.vuLevel

                binding.tvMetrics.visibility = if (showTelemetry) View.VISIBLE else View.GONE
                binding.tvMetrics.text = String.format(
                    Locale.US,
                    "ASR: %.0f ms | Dịch: %.0f ms | TTS: %.0f ms | Tổng: %.0f ms\nHàng đợi Q_dur: %.1fs | Tốc độ: %.2fx (%s) | #%d",
                    st.lastAsrMs,
                    st.lastTranslateMs,
                    st.lastTtsMs,
                    st.lastTotalMs,
                    st.queueDurationSec,
                    st.playbackSpeed,
                    st.pacingMode,
                    st.segmentCount,
                )

                if (st.lastSourceText.isNotBlank()) {
                    binding.tvLastSource.visibility = View.VISIBLE
                    binding.tvLastSource.text = st.lastSourceText
                }
                if (st.lastTargetText.isNotBlank()) {
                    binding.tvLastTarget.text = st.lastTargetText
                }
            }
        }
    }
}
