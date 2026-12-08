package com.agentroom.app

import android.content.Context
import android.graphics.Typeface
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.content.ContextCompat
import com.agentroom.app.net.Artifact

/**
 * 过程步骤的展示：一行摘要 → 一行一条 → 单条输出。
 *
 * 三级是有意为之的。手机上「agent 干了什么」有两种读法：
 * 只想知道大概（占 90%），或者要查某条命令到底输出了什么（占 10%）。
 * 全都摊开会让一条消息占三屏，纯摘要又让人没法查证，所以默认给一行，
 * 想看哪一层就点哪一层。
 *
 * 视觉照 t3code 的 work log：不套卡片、不加背景，就是一条条 26dp 高的
 * 细行，左边一个 20dp 图标槽，文字用次要色。套背景的话，一屏里会出现
 * 「消息块 + 步骤卡 + 代码块」三种边框互相打架；细行反而更清楚——
 * 它们本来就是主线的旁注，不该和正文抢层级。
 *
 * 摘要里失败永远单独计数并标红：埋在折叠里的一次失败，
 * 比不显示更糟——用户会以为全跑通了。
 */
object WorkLogView {

    /** 行高，和 t3code 的 min-h-6（24dp）对齐；这里给 26dp 更好按 */
    private val ROW_H = 26f

    /** 图标槽宽度：文字从 20dp 之后开始 */
    private val GUTTER = 20f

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
        val failures = items.count { it.state == WorkLog.State.FAILED }

        val head = LinearLayout(ctx)
        head.orientation = LinearLayout.HORIZONTAL
        head.gravity = Gravity.CENTER_VERTICAL
        head.minimumHeight = dp(ctx, ROW_H)
        head.isClickable = true
        head.setOnClickListener { onToggle() }

        head.addView(mark(ctx, if (running) WorkLog.Action.THINK else WorkLog.Action.OTHER,
            when {
                bad -> R.color.danger
                running -> R.color.brand
                else -> R.color.sub
            }))

        val title = TextView(ctx)
        title.text = WorkLog.summary(items)
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
        title.setTextColor(ContextCompat.getColor(ctx, if (running) R.color.ink else R.color.sub))
        title.maxLines = 1
        title.ellipsize = android.text.TextUtils.TruncateAt.END
        title.layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        head.addView(title)

        val tail = TextView(ctx)
        tail.text = when {
            bad -> "$failures 失败"
            running -> "运行中"
            else -> if (open) "收起" else "展开"
        }
        tail.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
        tail.setTextColor(
            ContextCompat.getColor(
                ctx,
                when {
                    bad -> R.color.danger
                    running -> R.color.brand
                    else -> R.color.hint
                }
            )
        )
        tail.setPadding(dp(ctx, 8f), 0, 0, 0)
        head.addView(tail)

        box.addView(head)
        if (!open) return box

        val body = LinearLayout(ctx)
        body.orientation = LinearLayout.VERTICAL
        val blp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        blp.topMargin = dp(ctx, 2f)
        body.layoutParams = blp
        box.addView(body)

        items.forEachIndexed { i, item ->
            val row = LinearLayout(ctx)
            row.orientation = LinearLayout.VERTICAL

            val line = LinearLayout(ctx)
            line.orientation = LinearLayout.HORIZONTAL
            line.gravity = Gravity.CENTER_VERTICAL
            line.minimumHeight = dp(ctx, ROW_H)

            // 失败优先于一切：一条红比一行正常色有用
            val tone = when (item.state) {
                WorkLog.State.FAILED -> R.color.danger
                WorkLog.State.RUNNING -> R.color.brand
                WorkLog.State.STOPPED -> R.color.hint
                else -> R.color.sub
            }
            line.addView(mark(ctx, item.action, tone))

            val label = TextView(ctx)
            label.text = item.label
            label.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            label.setTextColor(
                ContextCompat.getColor(
                    ctx,
                    if (item.state == WorkLog.State.OK || item.state == WorkLog.State.NEUTRAL) {
                        R.color.ink
                    } else {
                        tone
                    }
                )
            )
            // 命令用等宽：命令行里空格和引号是信息的一部分，比例字体看不出对齐
            if (item.action == WorkLog.Action.COMMAND) label.typeface = Typeface.MONOSPACE
            label.maxLines = 2
            label.ellipsize = android.text.TextUtils.TruncateAt.END
            label.layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            line.addView(label)

            val expandable = item.detail.isNotBlank()
            if (expandable) {
                val more = TextView(ctx)
                more.text = if (i in openSteps) "收起" else "输出"
                more.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
                more.setTextColor(ContextCompat.getColor(ctx, R.color.hint))
                more.setPadding(dp(ctx, 8f), 0, 0, 0)
                line.addView(more)
                line.isClickable = true
                line.setOnClickListener { onStep(i) }
            }
            row.addView(line)

            if (expandable && i in openSteps) {
                // 输出体：缩进到图标槽之后，左边一条发丝线当引线。
                // 不用背景块——几段输出连着看时一格格灰底会把眼睛切碎。
                val wrap = LinearLayout(ctx)
                wrap.orientation = LinearLayout.HORIZONTAL
                val wlp = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                )
                wlp.marginStart = dp(ctx, GUTTER)
                wlp.bottomMargin = dp(ctx, 6f)
                wrap.layoutParams = wlp

                val rail = View(ctx)
                rail.setBackgroundColor(ContextCompat.getColor(ctx, R.color.divider))
                val rlp = LinearLayout.LayoutParams(dp(ctx, 1f), LinearLayout.LayoutParams.MATCH_PARENT)
                rlp.marginEnd = dp(ctx, 10f)
                rail.layoutParams = rlp
                wrap.addView(rail)

                val out = TextView(ctx)
                out.text = item.detail
                out.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
                out.typeface = Typeface.MONOSPACE
                out.setTextColor(ContextCompat.getColor(ctx, R.color.sub))
                out.setTextIsSelectable(true)
                out.setLineSpacing(dp(ctx, 2f).toFloat(), 1f)
                out.layoutParams = LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f
                )
                wrap.addView(out)
                row.addView(wrap)
            }

            // 完整输出 / 变更文件落盘后只留一个入口，不把几 MB 内容塞进消息
            val atts = listOfNotNull(item.step.artifact) + item.step.artifacts
            for (a in atts) {
                if (a.id.isEmpty()) continue
                val link = TextView(ctx)
                link.text = "↓ ${a.name}（${ChatAdapter.sizeText(a.size)}）"
                link.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
                link.setTextColor(ContextCompat.getColor(ctx, R.color.brand))
                link.setPadding(dp(ctx, GUTTER), dp(ctx, 2f), 0, dp(ctx, 2f))
                link.setOnClickListener { onArtifact(a, false) }
                row.addView(link)
            }

            body.addView(row)
        }
        return box
    }

    /**
     * 图标槽。t3code 用的是 SVG 线条图标，这里用同族的几何字符：
     * 命令行 `❯`、读文件 `▤`、搜索 `◎`、改文件 `✎`、思考 `◦`。
     * 都是单字符、等宽对齐，换字号也不会跑位。
     */
    private fun mark(ctx: Context, action: WorkLog.Action, colorRes: Int): TextView {
        val v = TextView(ctx)
        v.text = when (action) {
            WorkLog.Action.COMMAND -> "❯"
            WorkLog.Action.READ -> "▤"
            WorkLog.Action.SEARCH -> "◎"
            WorkLog.Action.EDIT -> "✎"
            WorkLog.Action.THINK -> "◦"
            else -> "·"
        }
        v.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
        v.setTextColor(ContextCompat.getColor(ctx, colorRes))
        v.gravity = Gravity.CENTER
        v.layoutParams = LinearLayout.LayoutParams(dp(ctx, GUTTER), LinearLayout.LayoutParams.WRAP_CONTENT)
        return v
    }

    private fun dp(ctx: Context, v: Float): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, ctx.resources.displayMetrics).toInt()
}
