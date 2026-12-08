package com.agentroom.app

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import com.agentroom.app.net.Artifact

/**
 * 过程步骤的展示：一行摘要 → 一行一条 → 单条输出。
 *
 * 三级是有意为之的。手机上「agent 干了什么」有两种读法：
 * 只想知道大概（占 90%），或者要查某条命令到底输出了什么（占 10%）。
 * 全都摊开会让一条消息占三屏，纯摘要又让人没法查证，所以默认给一行，
 * 想看哪一层就点哪一层。
 *
 * 摘要里失败永远单独计数并标红：埋在折叠里的一次失败，
 * 比不显示更糟——用户会以为全跑通了。
 */
object WorkLogView {

    private const val INK = "#3F454C"
    private const val SUB = "#8A8F99"
    private const val BAD = "#C0392B"
    private const val BRAND = "#1A7FD4"
    private const val BG = "#F4F6F8"
    private const val OUT_BG = "#FBFBFC"

    fun build(
        ctx: Context,
        items: List<WorkLog.Item>,
        open: Boolean,
        openSteps: Set<Int>,
        onToggle: () -> Unit,
        onStep: (Int) -> Unit,
        onArtifact: (Artifact, Boolean) -> Unit,
    ): View {
        val box = LinearLayout(ctx)
        box.orientation = LinearLayout.VERTICAL

        val bad = WorkLog.hasFailure(items)
        val running = WorkLog.isRunning(items)

        val head = LinearLayout(ctx)
        head.orientation = LinearLayout.HORIZONTAL
        head.gravity = Gravity.CENTER_VERTICAL
        head.setPadding(dp(ctx, 9f), dp(ctx, 7f), dp(ctx, 9f), dp(ctx, 7f))
        head.background = rounded(ctx, 8f, BG)
        head.isClickable = true
        head.setOnClickListener { onToggle() }

        // 摘要前那个小符号：跑着是跳动的点，失败是叉，正常是折线
        val mark = TextView(ctx)
        mark.text = when {
            running -> "●"
            bad -> "✕"
            else -> "≡"
        }
        mark.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10.5f)
        mark.setTextColor(Color.parseColor(if (bad) BAD else if (running) BRAND else SUB))
        mark.setPadding(0, 0, dp(ctx, 6f), 0)
        head.addView(mark)

        val title = TextView(ctx)
        title.text = if (running) "正在执行 · " + WorkLog.summary(items) else WorkLog.summary(items)
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
        title.setTextColor(Color.parseColor(if (bad) BAD else if (running) BRAND else INK))
        title.maxLines = 2
        title.layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        head.addView(title)

        val chev = TextView(ctx)
        chev.text = if (open) "▾" else "▸"
        chev.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10f)
        chev.setTextColor(Color.parseColor(SUB))
        chev.setPadding(dp(ctx, 6f), 0, 0, 0)
        head.addView(chev)

        box.addView(head)
        if (!open) return box

        val body = LinearLayout(ctx)
        body.orientation = LinearLayout.VERTICAL
        body.setPadding(dp(ctx, 2f), dp(ctx, 4f), 0, 0)
        box.addView(body)

        items.forEachIndexed { i, item ->
            val row = LinearLayout(ctx)
            row.orientation = LinearLayout.VERTICAL
            row.setPadding(0, dp(ctx, 3f), 0, dp(ctx, 3f))

            val line = LinearLayout(ctx)
            line.orientation = LinearLayout.HORIZONTAL
            line.gravity = Gravity.TOP

            val st = TextView(ctx)
            st.text = when (item.state) {
                WorkLog.State.RUNNING -> "●"
                WorkLog.State.FAILED -> "✕"
                WorkLog.State.STOPPED -> "–"
                WorkLog.State.OK -> "·"
                WorkLog.State.NEUTRAL -> "·"
            }
            st.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
            st.setTextColor(
                Color.parseColor(
                    when (item.state) {
                        WorkLog.State.RUNNING -> BRAND
                        WorkLog.State.FAILED -> BAD
                        else -> SUB
                    }
                )
            )
            st.setPadding(dp(ctx, 4f), 0, dp(ctx, 6f), 0)
            line.addView(st)

            val label = TextView(ctx)
            label.text = item.label
            label.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            label.setTextColor(
                Color.parseColor(
                    when (item.state) {
                        WorkLog.State.FAILED -> BAD
                        WorkLog.State.RUNNING -> BRAND
                        else -> INK
                    }
                )
            )
            if (item.action == WorkLog.Action.COMMAND || item.action == WorkLog.Action.READ ||
                item.action == WorkLog.Action.SEARCH
            ) {
                label.typeface = Typeface.MONOSPACE
            }
            label.setLineSpacing(dp(ctx, 2f).toFloat(), 1f)
            label.layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            line.addView(label)

            val expandable = item.detail.isNotBlank()
            if (expandable) {
                val more = TextView(ctx)
                more.text = if (i in openSteps) "收起" else "输出"
                more.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
                more.setTextColor(Color.parseColor(BRAND))
                more.setPadding(dp(ctx, 6f), 0, dp(ctx, 4f), 0)
                line.addView(more)
                line.isClickable = true
                line.setOnClickListener { onStep(i) }
            }

            row.addView(line)

            if (expandable && i in openSteps) {
                val out = TextView(ctx)
                out.text = item.detail
                out.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
                out.typeface = Typeface.MONOSPACE
                out.setTextColor(Color.parseColor(INK))
                out.setTextIsSelectable(true)
                out.setLineSpacing(dp(ctx, 2f).toFloat(), 1f)
                out.setPadding(dp(ctx, 10f), dp(ctx, 6f), dp(ctx, 8f), dp(ctx, 6f))
                out.background = rounded(ctx, 6f, OUT_BG)
                val lp = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                )
                lp.topMargin = dp(ctx, 4f)
                lp.marginStart = dp(ctx, 12f)
                out.layoutParams = lp
                row.addView(out)
            }

            // 完整输出 / 变更文件落盘后只留一个入口，不把几 MB 内容塞进消息
            // （服务端已经截断并落到产物里，这里点开就是下载/预览）
            val atts = listOfNotNull(item.step.artifact) + item.step.artifacts
            for (a in atts) {
                if (a.id.isEmpty()) continue
                val link = TextView(ctx)
                link.text = "↓ ${a.name}（${ChatAdapter.sizeText(a.size)}）"
                link.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
                link.setTextColor(Color.parseColor(BRAND))
                link.setPadding(dp(ctx, 22f), dp(ctx, 3f), 0, dp(ctx, 3f))
                link.setOnClickListener { onArtifact(a, false) }
                row.addView(link)
            }

            body.addView(row)
        }
        return box
    }

    private fun rounded(ctx: Context, r: Float, color: String): GradientDrawable {
        val g = GradientDrawable()
        g.cornerRadius = dp(ctx, r).toFloat()
        g.setColor(Color.parseColor(color))
        return g
    }

    private fun dp(ctx: Context, v: Float): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, ctx.resources.displayMetrics).toInt()
}
