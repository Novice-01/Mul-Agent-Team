package com.agentroom.app

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.TextPaint
import android.text.method.LinkMovementMethod
import android.text.style.BackgroundColorSpan
import android.text.style.ClickableSpan
import android.text.style.RelativeSizeSpan
import android.text.style.StyleSpan
import android.text.style.TypefaceSpan
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.agentroom.app.net.Artifact

/**
 * 把 markdown 拆成「文字块 + 代码块」，给安卓端用。
 *
 * 为什么不用 Markwon：
 *   这里只要代码块等宽可横滚、标题加粗、列表符号对齐，手写不到 150 行；
 *   引一个几 MB 的库，换来的是又一套我不能在这台机器上验证的渲染行为。
 *
 * 为什么代码块要单独成块、还套横向滚动：
 *   塞进同一个 TextView 里就只能换行，`if (a && b) {` 断成两截之后没法读，
 *   更重要的是没法整段复制。回收列表里一层 HorizontalScrollView 不会
 *   破坏复用（它不回收自己的子视图）。
 */
object MdRender {

    const val KIND_TEXT = 0
    const val KIND_CODE = 1
    const val KIND_TABLE = 2
    const val KIND_RULE = 3

    class Block(val kind: Int, val lang: String, val text: String) {
        val code: Boolean get() = kind == KIND_CODE
    }

    private val FENCE_OPEN = Regex("^\\s*(`{3,}|~{3,})\\s*([\\w+#.-]*)\\s*$")
    private val FENCE_ANY = Regex("^\\s*(`{3,}|~{3,})\\s*$")
    private val HEADING = Regex("^\\s{0,3}(#{1,6})\\s+(.*?)\\s*#*\\s*$")
    private val BULLET = Regex("^\\s*([-*+])\\s+(.*)$")
    private val TASK = Regex("^\\s*([-*+])\\s+\\[([ xX])\\]\\s+(.*)$")
    private val ORDERED = Regex("^\\s*(\\d+[.)])\\s+(.*)$")
    private val RULE = Regex("^\\s*([-*_])\\s*(\\1\\s*){2,}$")
    private val TABLE_SEP = Regex("^\\|?\\s*:?-{3,}:?\\s*(\\|\\s*:?-{3,}:?\\s*)+\\|?$")

    /** 按围栏/表格/分割线切成块。剩下的都归文字块。 */
    fun split(src: String): List<Block> {
        val text = src.replace("\r\n", "\n")
        val out = ArrayList<Block>()
        val buf = StringBuilder()
        val lines = text.split("\n")
        var i = 0

        fun flush() {
            if (buf.isNotEmpty()) {
                out.add(Block(KIND_TEXT, "", buf.toString().trim('\n')))
                buf.setLength(0)
            }
        }

        while (i < lines.size) {
            val line = lines[i]
            val open = FENCE_OPEN.find(line)
            if (open != null) {
                flush()
                val mark = open.groupValues[1]
                val lang = open.groupValues[2]
                val body = StringBuilder()
                i++
                while (i < lines.size) {
                    val c = FENCE_ANY.find(lines[i])
                    if (c != null && c.groupValues[1][0] == mark[0] &&
                        c.groupValues[1].length >= mark.length
                    ) {
                        i++
                        break
                    }
                    body.append(lines[i]).append('\n')
                    i++
                }
                out.add(Block(KIND_CODE, lang, body.toString().trim('\n')))
                continue
            }
            if (RULE.matches(line)) {
                flush()
                out.add(Block(KIND_RULE, "", ""))
                i++
                continue
            }
            // 表格：本行有竖线，下一行是 |---|---| 分隔行
            if (line.contains('|') && i + 1 < lines.size && TABLE_SEP.matches(lines[i + 1].trim())) {
                flush()
                val body = StringBuilder()
                body.append(line).append('\n').append(lines[i + 1]).append('\n')
                i += 2
                while (i < lines.size && lines[i].contains('|') && lines[i].isNotBlank()) {
                    body.append(lines[i]).append('\n')
                    i++
                }
                out.add(Block(KIND_TABLE, "", body.toString().trim('\n')))
                continue
            }
            buf.append(line).append('\n')
            i++
        }
        flush()
        return out
    }

    /**
     * 文字块 → 带样式的文本。
     *
     * 只做四件事：标题加粗放大、列表符号统一、行内代码等宽、去掉 ** ~~ 标记。
     * 不追求完整语法——文字块里剩下的标记最多看着多余，不会让人读错；
     * 而代码块走的是另一条路，一个字都不改。
     */
    fun span(text: String): CharSequence {
        val sb = SpannableStringBuilder()
        val lines = text.split("\n")
        for ((idx, raw) in lines.withIndex()) {
            if (idx > 0) sb.append('\n')
            val line = raw.trimEnd()

            val h = HEADING.find(line)
            if (h != null) {
                val start = sb.length
                sb.append(inline(h.groupValues[2]))
                val end = sb.length
                if (end > start) {
                    sb.setSpan(StyleSpan(Typeface.BOLD), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                    if (h.groupValues[1].length <= 2) {
                        sb.setSpan(RelativeSizeSpan(1.12f), start, end,
                            Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                    }
                }
                continue
            }

            val task = TASK.find(line)
            if (task != null) {
                val done = task.groupValues[2].isNotBlank()
                sb.append(if (done) "☑  " else "☐  ").append(inline(task.groupValues[3]))
                continue
            }
            val b = BULLET.find(line)
            if (b != null) {
                sb.append("•  ").append(inline(b.groupValues[2]))
                continue
            }
            val o = ORDERED.find(line)
            if (o != null) {
                sb.append(o.groupValues[1]).append(' ').append(inline(o.groupValues[2]))
                continue
            }
            if (line.startsWith("> ")) {
                sb.append("│ ").append(inline(line.substring(2)))
                continue
            }
            sb.append(inline(line))
        }
        return sb
    }

    /** 行内标记：**加粗**、~~删除~~、`代码`、[文字](链接)。链接只留文字。 */
    private fun inline(s: String): CharSequence {
        val sb = SpannableStringBuilder()
        var i = 0
        while (i < s.length) {
            if (s.startsWith("`", i)) {
                val end = s.indexOf('`', i + 1)
                if (end > i + 1) {
                    val start = sb.length
                    sb.append(s, i + 1, end)
                    markCode(sb, start, sb.length)
                    i = end + 1
                    continue
                }
            }
            if (s.startsWith("**", i)) {
                val end = s.indexOf("**", i + 2)
                if (end > i + 2) {
                    val start = sb.length
                    sb.append(s, i + 2, end)
                    sb.setSpan(StyleSpan(Typeface.BOLD), start, sb.length,
                        Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                    i = end + 2
                    continue
                }
            }
            if (s.startsWith("~~", i)) {
                val end = s.indexOf("~~", i + 2)
                if (end > i + 2) {
                    val start = sb.length
                    sb.append(s, i + 2, end)
                    sb.setSpan(android.text.style.StrikethroughSpan(), start, sb.length,
                        Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                    i = end + 2
                    continue
                }
            }
            if (s.startsWith("[", i)) {
                val close = s.indexOf(']', i + 1)
                if (close > i + 1 && close + 1 < s.length && s[close + 1] == '(') {
                    val paren = s.indexOf(')', close + 2)
                    if (paren > close + 1) {
                        val label = s.substring(i + 1, close)
                        val url = s.substring(close + 2, paren)
                        val start = sb.length
                        sb.append(label)
                        sb.setSpan(object : ClickableSpan() {
                            override fun onClick(widget: View) {
                                runCatching {
                                    widget.context.startActivity(
                                        Intent(Intent.ACTION_VIEW, Uri.parse(url))
                                    )
                                }
                            }

                            override fun updateDrawState(ds: TextPaint) {
                                ds.color = 0xFF0A84FF.toInt()
                                ds.isUnderlineText = false
                            }
                        }, start, sb.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                        i = paren + 1
                        continue
                    }
                }
            }
            sb.append(s[i])
            i++
        }
        return sb
    }

    private fun markCode(sb: SpannableStringBuilder, start: Int, end: Int) {
        if (end <= start) return
        sb.setSpan(TypefaceSpan("monospace"), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        sb.setSpan(BackgroundColorSpan(0x14000000), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
    }

    // ------------------------------------------------------------ 视图

    fun textView(ctx: Context, text: CharSequence): TextView {
        val tv = TextView(ctx)
        tv.text = text
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
        tv.setTextColor(Color.parseColor("#1A1A1A"))
        // setLineSpacing 收 Float：dp() 返回 Int（dp 本身是整数像素，不会丢精度），这里显式转
        tv.setLineSpacing(dp(ctx, 3f).toFloat(), 1f)
        // WRAP_CONTENT：这些块挂在 wrap_content 的气泡里，写 MATCH_PARENT 会先
        // 把整行可用宽度要下来，短消息的气泡就被撑成满宽（见 MaxWidthLinearLayout）。
        // 宽度上限由气泡容器统一给，这里只管按内容撑开、到上限自动折行。
        tv.layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        // 让 [文字](链接) 能点开浏览器；没有链接时这行也不会有副作用
        tv.movementMethod = LinkMovementMethod.getInstance()
        return tv
    }

    /**
     * 代码块：等宽、浅底、不换行、可横向滑动，右上角可一键复制。
     *
     * collapsed=true 且行数多时只给一张「代码块（N 行）」的卡片，
     * 避免折叠预览把代码截成半截——点了走「展开全文」。
     */
    fun codeView(
        ctx: Context,
        lang: String,
        body: String,
        collapsed: Boolean = false,
        onExpand: (() -> Unit)? = null,
    ): View {
        val lineCount = body.count { it == '\n' } + 1
        if (collapsed && lineCount > 12 && onExpand != null) {
            val card = TextView(ctx)
            card.text = "代码块（${lineCount} 行）· 展开查看"
            card.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            card.setTextColor(Color.parseColor("#0A84FF"))
            card.setPadding(dp(ctx, 12f), dp(ctx, 10f), dp(ctx, 12f), dp(ctx, 10f))
            val cbg = GradientDrawable()
            cbg.cornerRadius = dp(ctx, 8f).toFloat()
            cbg.setColor(Color.parseColor("#F6F7F9"))
            cbg.setStroke(dp(ctx, 1f), Color.parseColor("#E6E8EC"))
            card.background = cbg
            card.setOnClickListener { onExpand() }
            val clp = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            )
            clp.topMargin = dp(ctx, 6f)
            clp.bottomMargin = dp(ctx, 2f)
            card.layoutParams = clp
            return card
        }

        val wrap = LinearLayout(ctx)
        wrap.orientation = LinearLayout.VERTICAL
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(ctx, 6f)
        lp.bottomMargin = dp(ctx, 2f)
        wrap.layoutParams = lp

        val bg = GradientDrawable()
        bg.cornerRadius = dp(ctx, 8f).toFloat()
        bg.setColor(Color.parseColor("#F6F7F9"))
        bg.setStroke(dp(ctx, 1f), Color.parseColor("#E6E8EC"))
        wrap.background = bg

        // 语言 + 复制：复制按钮比让用户长按选中再复制省事得多
        val header = LinearLayout(ctx)
        header.orientation = LinearLayout.HORIZONTAL
        header.gravity = Gravity.CENTER_VERTICAL
        header.setPadding(dp(ctx, 10f), dp(ctx, 5f), dp(ctx, 6f), 0)

        val tag = TextView(ctx)
        tag.text = lang.ifEmpty { "代码" }
        tag.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10f)
        tag.setTextColor(Color.parseColor("#8A8F99"))
        tag.layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        header.addView(tag)

        val copy = TextView(ctx)
        copy.text = "复制"
        copy.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
        copy.setTextColor(Color.parseColor("#0A84FF"))
        copy.setPadding(dp(ctx, 8f), dp(ctx, 2f), dp(ctx, 8f), dp(ctx, 2f))
        copy.setOnClickListener {
            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("code", body))
            Toast.makeText(ctx, "已复制", Toast.LENGTH_SHORT).show()
        }
        header.addView(copy)

        val scroll = HorizontalScrollView(ctx)
        scroll.isHorizontalScrollBarEnabled = true

        val tv = TextView(ctx)
        tv.text = body
        tv.typeface = Typeface.MONOSPACE
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
        tv.setTextColor(Color.parseColor("#2E3338"))
        tv.setLineSpacing(dp(ctx, 2f).toFloat(), 1f)
        tv.setTextIsSelectable(true)          // 代码必须能选中复制
        tv.setHorizontallyScrolling(true)     // 不折行，靠外层滚动
        tv.setPadding(dp(ctx, 10f), dp(ctx, 8f), dp(ctx, 10f), dp(ctx, 8f))
        scroll.addView(tv)

        wrap.addView(header)
        wrap.addView(scroll)
        return wrap
    }

    /** 表格：整块横向滚动，表头浅底加粗，列宽按内容撑开 */
    fun tableView(ctx: Context, raw: String): View {
        val lines = raw.trim().split("\n").filter { it.contains('|') }
        if (lines.size < 2) return ruleView(ctx)

        fun cells(line: String): List<String> =
            line.trim().trim('|').split('|').map { it.trim() }

        val head = cells(lines[0])
        val rows = lines.drop(2).map { cells(it) }

        val scroll = HorizontalScrollView(ctx)
        scroll.isHorizontalScrollBarEnabled = true
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(ctx, 6f)
        lp.bottomMargin = dp(ctx, 4f)
        scroll.layoutParams = lp

        val box = LinearLayout(ctx)
        box.orientation = LinearLayout.VERTICAL
        val bg = GradientDrawable()
        bg.cornerRadius = dp(ctx, 8f).toFloat()
        bg.setColor(Color.WHITE)
        bg.setStroke(dp(ctx, 1f), Color.parseColor("#E6E8EC"))
        box.background = bg

        box.addView(tableRow(ctx, head, true))
        for (r in rows) {
            val div = View(ctx)
            div.setBackgroundColor(Color.parseColor("#ECEDF0"))
            box.addView(div, LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(ctx, 1f)
            ))
            box.addView(tableRow(ctx, r, false))
        }
        scroll.addView(box)
        return scroll
    }

    private fun tableRow(ctx: Context, cells: List<String>, header: Boolean): View {
        val row = LinearLayout(ctx)
        row.orientation = LinearLayout.HORIZONTAL
        for (c in cells) {
            val tv = TextView(ctx)
            tv.text = inline(c)
            tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            tv.setTextColor(Color.parseColor(if (header) "#3F454C" else "#2E3338"))
            if (header) tv.setTypeface(null, Typeface.BOLD)
            tv.setPadding(dp(ctx, 10f), dp(ctx, 7f), dp(ctx, 10f), dp(ctx, 7f))
            tv.minWidth = dp(ctx, 64f)
            row.addView(tv)
        }
        if (header) row.setBackgroundColor(Color.parseColor("#F6F7F9"))
        return row
    }

    /** 分割线 */
    fun ruleView(ctx: Context): View {
        val v = View(ctx)
        v.setBackgroundColor(Color.parseColor("#ECEDF0"))
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, dp(ctx, 1f)
        )
        lp.topMargin = dp(ctx, 8f)
        lp.bottomMargin = dp(ctx, 8f)
        v.layoutParams = lp
        return v
    }

    /** 过程步骤：默认收起，点一下展开。 */
    fun stepsView(ctx: Context, steps: List<com.agentroom.app.net.Step>,
                  onArtifact: (Artifact, Boolean) -> Unit): View {
        val box = LinearLayout(ctx)
        box.orientation = LinearLayout.VERTICAL
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(ctx, 6f)
        box.layoutParams = lp

        val head = TextView(ctx)
        head.text = "执行过程（${steps.size} 步）"
        head.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
        head.setTextColor(Color.parseColor("#5A6068"))
        head.setPadding(dp(ctx, 8f), dp(ctx, 6f), dp(ctx, 8f), dp(ctx, 6f))
        head.setBackgroundColor(Color.parseColor("#F4F6F8"))
        box.addView(head)

        val body = LinearLayout(ctx)
        body.orientation = LinearLayout.VERTICAL
        body.visibility = View.GONE
        body.setPadding(dp(ctx, 8f), dp(ctx, 6f), dp(ctx, 8f), dp(ctx, 6f))

        for (s in steps) {
            val line = TextView(ctx)
            val mark = when (s.type) {
                "command" -> "$ "
                "file" -> "± "
                "reasoning" -> "… "
                else -> "· "
            }
            line.text = mark + s.title + if (s.detail.isNotBlank()) "\n" + s.detail else ""
            line.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
            line.typeface = Typeface.MONOSPACE
            line.setTextColor(Color.parseColor("#3F454C"))
            line.setTextIsSelectable(true)
            line.setPadding(0, dp(ctx, 4f), 0, dp(ctx, 4f))
            body.addView(line)

            // 完整输出 / 变更文件落盘后，步骤里只留一个下载入口
            val atts = listOfNotNull(s.artifact) + s.artifacts
            for (a in atts) {
                if (a.id.isEmpty()) continue
                val link = TextView(ctx)
                link.text = "↓ ${a.name}（${ChatAdapter.sizeText(a.size)}）"
                link.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
                link.setTextColor(Color.parseColor("#1A7FD4"))
                link.setPadding(dp(ctx, 16f), dp(ctx, 2f), 0, dp(ctx, 3f))
                link.setOnClickListener { onArtifact(a, false) }
                body.addView(link)
            }
        }

        head.setOnClickListener {
            body.visibility = if (body.visibility == View.VISIBLE) View.GONE else View.VISIBLE
            head.text = "执行过程（${steps.size} 步）" +
                if (body.visibility == View.VISIBLE) "  ▾" else ""
        }
        box.addView(body)
        return box
    }

    private fun dp(ctx: Context, v: Float): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, ctx.resources.displayMetrics).toInt()
}
