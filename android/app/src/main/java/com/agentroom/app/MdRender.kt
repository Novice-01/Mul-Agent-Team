package com.agentroom.app

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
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
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.ContextCompat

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
    const val KIND_IMAGE = 4

    /** 图片块：text 是地址，lang 是 alt（拿不到 alt 时为空）。 */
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

    /**
     * 正文里的图片：`![alt](地址)`。地址里不认空格（markdown 的写法本来就要求
     * 有空格就转义），也不吃标题参数 `"..."`。
     */
    private val MD_IMG = Regex("!\\[([^\\]]*)\\]\\(\\s*<?([^)\\s>]+)>?(?:\\s+\"[^\"]*\")?\\s*\\)")

    /** agent 偶尔贴 HTML 的 <img>，独占一行时也认 */
    private val HTML_IMG = Regex(
        "<img\\b[^>]*\\bsrc\\s*=\\s*[\"']([^\"']+)[\"'][^>]*>",
        RegexOption.IGNORE_CASE)

    /** 这条消息里有没有图。用来决定「纯文本气泡」要不要改走富文本渲染。 */
    fun hasImage(src: String): Boolean = MD_IMG.containsMatchIn(src) || HTML_IMG.containsMatchIn(src)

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
            // 独占一行的图片（或一行就几张图）才单独成块。夹在句子里、
            // 前后还有字的图不拆——一段话被拆成「文字/图/文字」读起来更碎，
            // 那种情况只把标记去掉，留 alt 当文字。
            val imgs = MD_IMG.findAll(line).toList()
            if (imgs.isNotEmpty() && MD_IMG.replace(line, "").isBlank()) {
                flush()
                for (m in imgs) {
                    out.add(Block(KIND_IMAGE, m.groupValues[1], m.groupValues[2]))
                }
                i++
                continue
            }
            val htmlImgs = HTML_IMG.findAll(line).toList()
            if (htmlImgs.isNotEmpty() && HTML_IMG.replace(line, "").isBlank()) {
                flush()
                for (m in htmlImgs) {
                    out.add(Block(KIND_IMAGE, "", m.groupValues[1]))
                }
                i++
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
            // 行内图片：这里不放图（图片块由 split 单独出），只留 alt 当文字。
            // 不先吃掉这个分支的话，下面的 [文字](链接) 会把 "![](...)" 里的
            // 后半段当链接渲染，屏幕上就剩一个孤零零的 "!"。
            if (s.startsWith("![", i)) {
                val close = s.indexOf(']', i + 2)
                if (close >= i + 2 && close + 1 < s.length && s[close + 1] == '(') {
                    val paren = s.indexOf(')', close + 2)
                    if (paren > close + 1) {
                        val alt = s.substring(i + 2, close)
                        if (alt.isNotBlank()) sb.append(alt)
                        i = paren + 1
                        continue
                    }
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
                                // 链接色写死一个「深浅都亮得住」的 indigo：
                                // updateDrawState 拿不到 Context，取不了主题色资源
                                ds.color = 0xFF6366F1.toInt()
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
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14.5f)
        tv.setTextColor(ContextCompat.getColor(ctx, R.color.ink))
        // setLineSpacing 收 Float：dp() 返回 Int（dp 本身是整数像素，不会丢精度），这里显式转
        // 4dp 额外行距 ≈ t3code 的 leading-relaxed（1.625），长段落才不挤成一块
        tv.setLineSpacing(dp(ctx, 4f).toFloat(), 1f)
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
            card.setTextColor(ContextCompat.getColor(ctx, R.color.brand))
            card.setPadding(dp(ctx, 12f), dp(ctx, 10f), dp(ctx, 12f), dp(ctx, 10f))
            val cbg = GradientDrawable()
            cbg.cornerRadius = dp(ctx, 8f).toFloat()
            cbg.setColor(ContextCompat.getColor(ctx, R.color.code_bg))
            cbg.setStroke(dp(ctx, 1f), ContextCompat.getColor(ctx, R.color.divider))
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
        bg.setColor(ContextCompat.getColor(ctx, R.color.code_bg))
        bg.setStroke(dp(ctx, 1f), ContextCompat.getColor(ctx, R.color.divider))
        wrap.background = bg

        // 语言 + 复制：复制按钮比让用户长按选中再复制省事得多
        val header = LinearLayout(ctx)
        header.orientation = LinearLayout.HORIZONTAL
        header.gravity = Gravity.CENTER_VERTICAL
        header.setPadding(dp(ctx, 10f), dp(ctx, 5f), dp(ctx, 6f), 0)

        val tag = TextView(ctx)
        tag.text = lang.ifEmpty { "代码" }
        tag.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10f)
        tag.setTextColor(ContextCompat.getColor(ctx, R.color.sub))
        tag.layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        header.addView(tag)

        val copy = TextView(ctx)
        copy.text = "复制"
        copy.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
        copy.setTextColor(ContextCompat.getColor(ctx, R.color.brand))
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
        tv.setTextColor(ContextCompat.getColor(ctx, R.color.ink))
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
        bg.setColor(ContextCompat.getColor(ctx, R.color.card))
        bg.setStroke(dp(ctx, 1f), ContextCompat.getColor(ctx, R.color.divider))
        box.background = bg

        box.addView(tableRow(ctx, head, true))
        for (r in rows) {
            val div = View(ctx)
            div.setBackgroundColor(ContextCompat.getColor(ctx, R.color.divider))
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
            tv.setTextColor(ContextCompat.getColor(ctx, R.color.ink))
            if (header) tv.setTypeface(null, Typeface.BOLD)
            tv.setPadding(dp(ctx, 10f), dp(ctx, 7f), dp(ctx, 10f), dp(ctx, 7f))
            tv.minWidth = dp(ctx, 64f)
            row.addView(tv)
        }
        if (header) row.setBackgroundColor(ContextCompat.getColor(ctx, R.color.code_bg))
        return row
    }

    /** 分割线 */
    fun ruleView(ctx: Context): View {
        val v = View(ctx)
        v.setBackgroundColor(ContextCompat.getColor(ctx, R.color.divider))
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, dp(ctx, 1f)
        )
        lp.topMargin = dp(ctx, 8f)
        lp.bottomMargin = dp(ctx, 8f)
        v.layoutParams = lp
        return v
    }

    /**
     * 正文里的一张图。
     *
     * 这里只造一个「像图的容器」：圆角灰底、最小高度，图没到之前也不会把气泡
     * 撑成一根细线。真正的像素由调用方去取——地址可能是这台电脑上的路径，
     * 手机读不到，必须由服务端替它读（见服务端的 /api/media）。
     *
     * 不设最大高度：长截图本来就该整张看，硬裁一半比让人多滑两下更讨厌。
     */
    fun imageView(ctx: Context): ImageView {
        val iv = ImageView(ctx)
        iv.adjustViewBounds = true
        iv.scaleType = ImageView.ScaleType.FIT_CENTER
        iv.minimumHeight = dp(ctx, 96f)
        val bg = GradientDrawable()
        bg.cornerRadius = dp(ctx, 10f).toFloat()
        bg.setColor(ContextCompat.getColor(ctx, R.color.code_bg))
        iv.background = bg
        // 让圆角真的切掉图（API 21+，minSdk 24 稳）
        iv.clipToOutline = true
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(ctx, 6f)
        lp.bottomMargin = dp(ctx, 6f)
        iv.layoutParams = lp
        return iv
    }

    private fun dp(ctx: Context, v: Float): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, ctx.resources.displayMetrics).toInt()
}
