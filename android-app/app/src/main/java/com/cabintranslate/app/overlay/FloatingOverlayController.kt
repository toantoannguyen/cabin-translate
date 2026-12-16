package com.cabintranslate.app.overlay

import android.annotation.SuppressLint
import android.content.Context
import android.content.res.Configuration
import android.graphics.PixelFormat
import android.view.ContextThemeWrapper
import android.view.Gravity
import android.view.LayoutInflater
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView
import com.cabintranslate.app.R
import com.cabintranslate.app.model.CabinPrefs
import com.cabintranslate.app.model.CabinStateBus
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.launch
import java.util.Locale

/**
 * Draggable Floating Overlay HUD shown over Chrome / YouTube / Coursera / any video app.
 * Supports Light/Dark DayNight theme matching, 1-tap Quick Switch (E2E <-> 3-stage, EN <-> VI),
 * Pause/Resume, Mute, Collapse, and optional Telemetry.
 */
class FloatingOverlayController(
    private val context: Context,
    private val onTogglePause: () -> Boolean,
    private val onToggleMute: () -> Boolean,
    private val onQuickSwitchMode: () -> Unit,
    private val onQuickSwapLang: () -> Unit,
    private val onHideRequested: () -> Unit,
    private val onStopRequested: () -> Unit,
) {
    private val windowManager = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private var rootView: View? = null
    private var scope: CoroutineScope? = null
    private var collectorJob: Job? = null
    private var isCollapsed = false

    val isShowing: Boolean
        get() = rootView != null

    private fun buildThemedContext(): Context {
        val prefs = CabinPrefs.load(context)
        val nightFlag = if (prefs.themeMode == "light") {
            Configuration.UI_MODE_NIGHT_NO
        } else {
            Configuration.UI_MODE_NIGHT_YES
        }
        val cfg = Configuration(context.resources.configuration).apply {
            uiMode = (uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or nightFlag
        }
        val cfgCtx = context.createConfigurationContext(cfg)
        return ContextThemeWrapper(cfgCtx, R.style.Theme_CabinTranslate)
    }

    @SuppressLint("ClickableViewAccessibility", "InflateParams")
    fun show() {
        if (rootView != null) return

        val themedCtx = buildThemedContext()
        val view = LayoutInflater.from(themedCtx).inflate(R.layout.overlay_cabin_widget, null)
        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = 24
            y = 140
        }

        val header = view.findViewById<LinearLayout>(R.id.overlayHeader)
        val quickRow = view.findViewById<LinearLayout>(R.id.overlayQuickRow)
        val body = view.findViewById<LinearLayout>(R.id.overlayBody)
        val tvStatus = view.findViewById<TextView>(R.id.tvOverlayStatus)
        val tvTarget = view.findViewById<TextView>(R.id.tvOverlayTarget)
        val tvMeta = view.findViewById<TextView>(R.id.tvOverlayMeta)
        val btnPause = view.findViewById<TextView>(R.id.btnOverlayPause)
        val btnMute = view.findViewById<TextView>(R.id.btnOverlayMute)
        val btnCollapse = view.findViewById<TextView>(R.id.btnOverlayCollapse)
        val btnHide = view.findViewById<TextView>(R.id.btnOverlayHide)
        val btnStop = view.findViewById<TextView>(R.id.btnOverlayStop)
        val btnSwitchMode = view.findViewById<TextView>(R.id.btnOverlaySwitchMode)
        val btnSwapLang = view.findViewById<TextView>(R.id.btnOverlaySwapLang)

        var initialX = 0
        var initialY = 0
        var touchX = 0f
        var touchY = 0f
        header.setOnTouchListener { _, event ->
            when (event.action) {
                MotionEvent.ACTION_DOWN -> {
                    initialX = params.x
                    initialY = params.y
                    touchX = event.rawX
                    touchY = event.rawY
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    params.x = initialX + (event.rawX - touchX).toInt()
                    params.y = initialY + (event.rawY - touchY).toInt()
                    try {
                        windowManager.updateViewLayout(view, params)
                    } catch (_: Exception) {
                    }
                    true
                }
                else -> false
            }
        }

        btnPause.setOnClickListener {
            val paused = onTogglePause()
            btnPause.text = if (paused) "▶" else "⏸"
        }

        btnMute.setOnClickListener {
            val muted = onToggleMute()
            btnMute.text = if (muted) "🔇" else "🔊"
        }

        // Restore collapse state (e.g., after refreshTheme or re-show)
        val initialVis = if (isCollapsed) View.GONE else View.VISIBLE
        quickRow.visibility = initialVis
        body.visibility = initialVis
        btnCollapse.text = if (isCollapsed) "+" else "—"

        btnCollapse.setOnClickListener {
            isCollapsed = !isCollapsed
            val vis = if (isCollapsed) View.GONE else View.VISIBLE
            quickRow.visibility = vis
            body.visibility = vis
            btnCollapse.text = if (isCollapsed) "+" else "—"
        }

        btnHide.setOnClickListener {
            onHideRequested()
        }

        btnSwitchMode.setOnClickListener {
            onQuickSwitchMode()
        }

        btnSwapLang.setOnClickListener {
            onQuickSwapLang()
        }

        btnStop.setOnClickListener {
            onStopRequested()
        }

        windowManager.addView(view, params)
        rootView = view

        val uiScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
        scope = uiScope
        collectorJob = uiScope.launch {
            CabinStateBus.state.collectLatest { st ->
                val dot = when {
                    st.isPaused -> "⏸️"
                    st.isConnected -> "🟢"
                    else -> "🟡"
                }
                tvStatus.text = if (st.isPaused) {
                    "$dot Tạm dừng (chạm ▶)"
                } else {
                    "$dot Cabin Translate"
                }
                btnPause.text = if (st.isPaused) "▶" else "⏸"
                btnMute.text = if (st.isMuted) "🔇" else "🔊"

                btnSwitchMode.text = if (st.activeMode == "live_e2e") {
                    "🎭 E2E Cảm xúc ⇄"
                } else {
                    "⚡ 3 tầng Free ⇄"
                }
                btnSwapLang.text = "${st.activeSourceLang.uppercase(Locale.US)} ⇄ ${st.activeTargetLang.uppercase(Locale.US)}"

                tvTarget.text = when {
                    st.isPaused -> "Đang tạm dừng — chạm ▶ để dịch tiếp."
                    st.warningText.isNotBlank() -> st.warningText
                    st.lastTargetText.isNotBlank() -> st.lastTargetText
                    else -> "Đang lắng nghe âm thanh video..."
                }

                val showTech = CabinPrefs.load(context).showTelemetry
                tvMeta.visibility = if (showTech) View.VISIBLE else View.GONE
                if (showTech) {
                    tvMeta.text = String.format(
                        Locale.US,
                        "Trễ: %.0fms | %.2fx | Q: %.1fs (%s) | #%d",
                        st.lastTotalMs,
                        st.playbackSpeed,
                        st.queueDurationSec,
                        st.pacingMode,
                        st.segmentCount,
                    )
                }
            }
        }
    }

    fun refreshTheme() {
        if (rootView != null) {
            hide()
            show()
        }
    }

    fun hide() {
        collectorJob?.cancel()
        collectorJob = null
        scope?.cancel()
        scope = null

        rootView?.let { v ->
            try {
                windowManager.removeView(v)
            } catch (_: Exception) {
            }
        }
        rootView = null
    }
}
