package dev.agenthub.hub

import android.app.Activity
import android.content.Context
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.widget.CheckBox
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

object Ui {
    fun dp(ctx: Context, v: Int): Int = (v * ctx.resources.displayMetrics.density).toInt()

    fun ago(ms: Long): String {
        val sec = (ms / 1000).coerceAtLeast(0)
        return when {
            sec < 60 -> "${sec}s ago"
            sec < 3600 -> "${sec / 60}m ago"
            sec < 86400 -> "${sec / 3600}h ago"
            else -> "${sec / 86400}d ago"
        }
    }

    fun screen(a: Activity, title: String, back: Boolean = true): Pair<LinearLayout, LinearLayout> {
        val root = LinearLayout(a).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(a.getColor(R.color.app_bg))
        }
        val bar = LinearLayout(a).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(a.getColor(R.color.app_card))
            setPadding(dp(a, 16), dp(a, 12), dp(a, 16), dp(a, 12))
        }
        if (back) {
            val backBtn = text(a, "‹", 24f, R.color.app_accent, bold = true).apply {
                setPadding(0, 0, dp(a, 12), 0)
                setOnClickListener { a.finish() }
            }
            bar.addView(backBtn)
        }
        bar.addView(
            text(a, title, 18f, R.color.app_text, bold = true).apply {
                maxLines = 1
                ellipsize = TextUtils.TruncateAt.END
            },
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
        )
        root.addView(bar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(
            View(a).apply { setBackgroundColor(a.getColor(R.color.app_border)) },
            LinearLayout.LayoutParams(MATCH_PARENT, dp(a, 1)),
        )

        val scroll = ScrollView(a).apply { isVerticalScrollBarEnabled = false }
        val col = LinearLayout(a).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(a, 16), dp(a, 16), dp(a, 16), dp(a, 36))
        }
        scroll.addView(col, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        root.setOnApplyWindowInsetsListener { v, insets ->
            val top: Int
            val bottom: Int
            val left: Int
            val right: Int
            if (Build.VERSION.SDK_INT >= 30) {
                val b = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                top = b.top; bottom = b.bottom; left = b.left; right = b.right
            } else {
                @Suppress("DEPRECATION")
                top = insets.systemWindowInsetTop
                @Suppress("DEPRECATION")
                bottom = insets.systemWindowInsetBottom
                @Suppress("DEPRECATION")
                left = insets.systemWindowInsetLeft
                @Suppress("DEPRECATION")
                right = insets.systemWindowInsetRight
            }
            v.setPadding(left, top, right, bottom)
            insets
        }
        a.setContentView(root)
        root.requestApplyInsets()
        return col to bar
    }

    fun text(
        ctx: Context,
        value: String = "",
        size: Float = 14f,
        color: Int = R.color.app_text,
        bold: Boolean = false,
        maxLines: Int = Int.MAX_VALUE,
    ): TextView = TextView(ctx).apply {
        text = value
        textSize = size
        setTextColor(ctx.getColor(color))
        if (bold) setTypeface(typeface, Typeface.BOLD)
        if (maxLines < Int.MAX_VALUE) {
            this.maxLines = maxLines
            ellipsize = TextUtils.TruncateAt.END
        }
    }

    fun pill(ctx: Context, label: String, colorRes: Int, filled: Boolean = false): TextView = TextView(ctx).apply {
        text = label
        textSize = 10.5f
        setTypeface(typeface, Typeface.BOLD)
        setTextColor(ctx.getColor(if (filled) R.color.app_bg else colorRes))
        setPadding(dp(ctx, 8), dp(ctx, 3), dp(ctx, 8), dp(ctx, 3))
        background = GradientDrawable().apply {
            cornerRadius = dp(ctx, 99).toFloat()
            if (filled) {
                setColor(ctx.getColor(colorRes))
            } else {
                setColor(ctx.getColor(R.color.app_card_alt))
                setStroke(dp(ctx, 1), ctx.getColor(colorRes))
            }
        }
    }

    fun card(ctx: Context, borderColor: Int = R.color.app_border): LinearLayout = LinearLayout(ctx).apply {
        orientation = LinearLayout.VERTICAL
        val p = dp(ctx, 16)
        setPadding(p, dp(ctx, 14), p, dp(ctx, 14))
        background = GradientDrawable().apply {
            setColor(ctx.getColor(R.color.app_card))
            cornerRadius = dp(ctx, 14).toFloat()
            setStroke(dp(ctx, 1), ctx.getColor(borderColor))
        }
    }

    fun button(ctx: Context, label: String, primary: Boolean = false, onClick: () -> Unit): TextView = TextView(ctx).apply {
        text = label
        textSize = 13f
        setTypeface(typeface, Typeface.BOLD)
        gravity = Gravity.CENTER
        setTextColor(ctx.getColor(if (primary) R.color.app_bg else R.color.app_text))
        setPadding(dp(ctx, 12), dp(ctx, 8), dp(ctx, 12), dp(ctx, 8))
        background = GradientDrawable().apply {
            setColor(ctx.getColor(if (primary) R.color.app_accent else R.color.app_card_alt))
            cornerRadius = dp(ctx, 9).toFloat()
            if (!primary) setStroke(dp(ctx, 1), ctx.getColor(R.color.app_border))
        }
        setOnClickListener { onClick() }
    }

    fun iconButton(ctx: Context, symbol: String, onClick: () -> Unit): TextView = TextView(ctx).apply {
        text = symbol
        textSize = 18f
        gravity = Gravity.CENTER
        setTextColor(ctx.getColor(R.color.app_accent))
        setPadding(dp(ctx, 10), dp(ctx, 4), dp(ctx, 10), dp(ctx, 4))
        setOnClickListener { onClick() }
    }

    fun link(ctx: Context, label: String, colorRes: Int = R.color.app_accent, onClick: () -> Unit): TextView = TextView(ctx).apply {
        text = label
        textSize = 12.5f
        setTypeface(typeface, Typeface.BOLD)
        setTextColor(ctx.getColor(colorRes))
        setPadding(0, dp(ctx, 2), dp(ctx, 12), dp(ctx, 2))
        setOnClickListener { onClick() }
    }

    class AccessPicker(
        val view: LinearLayout,
        private val readBox: CheckBox,
        private val writeBox: CheckBox,
        private val allowWrite: Boolean,
        private val applyState: (String) -> Unit,
    ) {
        val mode: String
            get() = when {
                allowWrite && writeBox.isChecked -> "read_write"
                readBox.isChecked -> "read_only"
                else -> "chat_only"
            }

        fun setMode(next: String) {
            applyState(next)
        }
    }

    fun accessPicker(
        ctx: Context,
        initialMode: String,
        allowWrite: Boolean,
        onChange: (String) -> Unit = {},
    ): AccessPicker {
        val row = LinearLayout(ctx).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val readBox = CheckBox(ctx).apply {
            text = "Read"
            textSize = 12f
            setTextColor(ctx.getColor(R.color.app_text))
        }
        val writeBox = CheckBox(ctx).apply {
            text = "✎ Write"
            textSize = 12f
            isEnabled = allowWrite
            alpha = if (allowWrite) 1f else 0.42f
            setTextColor(ctx.getColor(if (allowWrite) R.color.app_amber else R.color.app_dim))
        }
        var updating = false
        lateinit var picker: AccessPicker

        fun styleBoxes() {
            readBox.setTextColor(ctx.getColor(if (readBox.isChecked && !writeBox.isChecked) R.color.app_green else R.color.app_text))
            writeBox.setTextColor(
                ctx.getColor(
                    when {
                        !allowWrite -> R.color.app_dim
                        writeBox.isChecked -> R.color.app_amber
                        else -> R.color.app_text
                    }
                )
            )
        }

        fun applyState(next: String) {
            updating = true
            val eff = if (!allowWrite && next == "read_write") "read_only" else next
            readBox.isChecked = eff == "read_only" || eff == "read_write"
            writeBox.isChecked = allowWrite && eff == "read_write"
            styleBoxes()
            updating = false
        }

        readBox.setOnCheckedChangeListener { _, checked ->
            if (updating) return@setOnCheckedChangeListener
            updating = true
            if (!checked) writeBox.isChecked = false
            styleBoxes()
            updating = false
            onChange(picker.mode)
        }
        writeBox.setOnCheckedChangeListener { _, checked ->
            if (updating) return@setOnCheckedChangeListener
            updating = true
            if (checked) readBox.isChecked = true
            styleBoxes()
            updating = false
            onChange(picker.mode)
        }

        row.addView(readBox, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
        row.addView(
            writeBox,
            LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { leftMargin = dp(ctx, 6) },
        )
        picker = AccessPicker(row, readBox, writeBox, allowWrite, ::applyState)
        applyState(initialMode)
        return picker
    }

    fun chip(
        ctx: Context,
        label: String,
        textColorRes: Int = R.color.app_text,
        borderColorRes: Int = R.color.app_border,
        bgColorRes: Int = R.color.app_card_alt,
    ): TextView = TextView(ctx).apply {
        text = label
        textSize = 11f
        maxLines = 1
        ellipsize = TextUtils.TruncateAt.END
        setTextColor(ctx.getColor(textColorRes))
        setPadding(dp(ctx, 7), dp(ctx, 3), dp(ctx, 7), dp(ctx, 3))
        background = GradientDrawable().apply {
            cornerRadius = dp(ctx, 6).toFloat()
            setColor(ctx.getColor(bgColorRes))
            setStroke(dp(ctx, 1), ctx.getColor(borderColorRes))
        }
    }

    fun quotaBar(ctx: Context, usedPercent: Double, fillColorRes: Int): View {
        val clamped = usedPercent.coerceIn(0.0, 100.0).toFloat()
        val track = LinearLayout(ctx).apply {
            orientation = LinearLayout.HORIZONTAL
            background = GradientDrawable().apply {
                cornerRadius = dp(ctx, 99).toFloat()
                setColor(ctx.getColor(R.color.app_bg))
                setStroke(dp(ctx, 1), ctx.getColor(R.color.app_border))
            }
        }
        val fill = View(ctx).apply {
            background = GradientDrawable().apply {
                cornerRadius = dp(ctx, 99).toFloat()
                setColor(ctx.getColor(fillColorRes))
            }
        }
        val h = dp(ctx, 6)
        if (clamped > 0f) {
            track.addView(fill, LinearLayout.LayoutParams(0, h, clamped))
        }
        if (clamped < 100f) {
            track.addView(View(ctx), LinearLayout.LayoutParams(0, h, 100f - clamped))
        }
        return track
    }

    class FlowLayout(ctx: Context, private val hGapPx: Int, private val vGapPx: Int) : ViewGroup(ctx) {
        override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
            val maxW = if (MeasureSpec.getMode(widthMeasureSpec) == MeasureSpec.UNSPECIFIED) {
                Int.MAX_VALUE
            } else {
                (MeasureSpec.getSize(widthMeasureSpec) - paddingLeft - paddingRight).coerceAtLeast(0)
            }
            var rowW = 0
            var rowH = 0
            var totalH = paddingTop + paddingBottom
            var maxRowW = 0
            val childWSpec = MeasureSpec.makeMeasureSpec(maxW, MeasureSpec.AT_MOST)
            val childHSpec = MeasureSpec.makeMeasureSpec(0, MeasureSpec.UNSPECIFIED)
            for (i in 0 until childCount) {
                val c = getChildAt(i)
                if (c.visibility == View.GONE) continue
                c.measure(childWSpec, childHSpec)
                val cw = c.measuredWidth
                val ch = c.measuredHeight
                if (rowW > 0 && rowW + hGapPx + cw > maxW) {
                    maxRowW = maxOf(maxRowW, rowW)
                    totalH += rowH + vGapPx
                    rowW = cw
                    rowH = ch
                } else {
                    rowW = if (rowW == 0) cw else rowW + hGapPx + cw
                    rowH = maxOf(rowH, ch)
                }
            }
            if (rowW > 0) {
                maxRowW = maxOf(maxRowW, rowW)
                totalH += rowH
            }
            val finalW = resolveSize(maxRowW + paddingLeft + paddingRight, widthMeasureSpec)
            val finalH = resolveSize(totalH, heightMeasureSpec)
            setMeasuredDimension(finalW, finalH)
        }

        override fun onLayout(changed: Boolean, l: Int, t: Int, r: Int, b: Int) {
            val maxW = (r - l - paddingLeft - paddingRight).coerceAtLeast(0)
            var x = paddingLeft
            var y = paddingTop
            var rowH = 0
            for (i in 0 until childCount) {
                val c = getChildAt(i)
                if (c.visibility == View.GONE) continue
                val cw = c.measuredWidth
                val ch = c.measuredHeight
                if (x > paddingLeft && x - paddingLeft + cw > maxW) {
                    x = paddingLeft
                    y += rowH + vGapPx
                    rowH = 0
                }
                c.layout(x, y, x + cw, y + ch)
                x += cw + hGapPx
                rowH = maxOf(rowH, ch)
            }
        }
    }

    fun flowLayout(ctx: Context, hGapDp: Int = 5, vGapDp: Int = 5): FlowLayout =
        FlowLayout(ctx, dp(ctx, hGapDp), dp(ctx, vGapDp))

    fun LinearLayout.add(v: View, width: Int = MATCH_PARENT, top: Int = 0) {
        addView(v, LinearLayout.LayoutParams(width, WRAP_CONTENT).apply { topMargin = dp(context, top) })
    }
}
