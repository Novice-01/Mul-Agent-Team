package com.agentroom.app

import android.content.Context
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.TextUtils
import android.text.style.ForegroundColorSpan
import android.util.TypedValue
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.content.ContextCompat
import androidx.core.view.doOnLayout
import androidx.recyclerview.widget.RecyclerView
import com.agentroom.app.net.Artifact
import com.agentroom.app.net.Msg
import com.agentroom.app.net.Step
import com.google.android.material.bottomsheet.BottomSheetDialog
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale

/**
 * 聊天列表。四种行：时间分隔 / 系统提示 / 我的 / 别人的。
 *
 * 特意没用 DiffUtil：这里的数据流很简单（要么整段替换，要么按 id 改一条），
 * 而 chunk 是逐行来的，用 DiffUtil 每来一行算一次反而更慢。
 * 直接维护 id -> 行号 的索引，改一条就 notifyItemChanged 一条。
 */
class ChatAdapter(
    private val onLongPress: (Msg) -> Unit,
    private val onArtifact: (Artifact, Boolean) -> Unit,
    private val onThumb: (Artifact, ImageView) -> Unit,
    /** 正文里的图：地址 + 那个 ImageView。像素由调用方去取（走服务端代理）。 */
    private val onImage: (String, ImageView) -> Unit = { _, _ -> },
    /** 点开正文里的图：看大图 */
    private val onImageOpen: (String, ImageView) -> Unit = { _, _ -> },
    /** 「等你选择」：点了第几个选项。回传的只是序号，选项文字由服务端保管。 */
    private val onAnswer: (Msg, Int) -> Unit = { _, _ -> },
    /** 权限审批：消息 id + 允许/拒绝 */
    private val onApprove: (Long, Boolean) -> Unit = { _, _ -> },
) : RecyclerView.Adapter<RecyclerView.ViewHolder>() {

    companion object {
        const val T_TIME = 0
        const val T_SYSTEM = 1
        const val T_ME = 2
        const val T_OTHER = 3
        const val T_ART = 4

        /** 比这个间隔久才插一条时间 */
        private const val TIME_GAP = 5 * 60.0

        /** 同一个人连续说话，间隔在这以内就算一组（头像/名字只显示一次） */
        private const val GROUP_GAP = 3 * 60.0

        const val PAYLOAD_TEXT = 1
        const val PAYLOAD_THINK = 2

        /**
         * 沉默多久才亮出「执行中」。
         * 太短的话，正常逐行吐字之间会一闪一闪，反而像坏了；1.5 秒只会在
         * 真的停住（模型在推理、命令在跑）时出现。
         */
        private const val THINK_AFTER = 1500L

        /** 点点的呼吸间隔 */
        private const val THINK_TICK = 450L

        /**
         * 折叠阈值，和网页端 index.html 的 FOLD_CHARS / FOLD_LINES 保持同一组数。
         *
         * 为什么两把尺子：代码类长文本行多字少（一行 20 字也占一行），
         * 散文类行少字多（一个自然段能上千字），只按一种算总有一种折叠得很怪。
         */
        private const val FOLD_CHARS = 1200
        private const val FOLD_LINES = 24

        /** 头像底色，按名字散列，同一个人永远是同一个颜色 */
        private val PALETTE = intArrayOf(
            0xFF5B8DEF.toInt(), 0xFF00C29A.toInt(), 0xFFF5A623.toInt(),
            0xFF9B59B6.toInt(), 0xFFEF6C57.toInt(), 0xFF3AA6A6.toInt(),
        )

        fun colorFor(key: String): Int =
            PALETTE[Math.floorMod(key.hashCode(), PALETTE.size)]

        fun initial(name: String): String =
            name.trim().take(1).uppercase(Locale.getDefault()).ifEmpty { "?" }

        fun sizeText(n: Long): String = when {
            n < 1024 -> "$n B"
            n < 1048576 -> "%.1f KB".format(n / 1024.0)
            else -> "%.1f MB".format(n / 1048576.0)
        }

        fun kindLabel(ctx: android.content.Context, kind: String): String = when (kind) {
            "command_output" -> ctx.getString(R.string.artifact_kind_command)
            "file_change" -> ctx.getString(R.string.artifact_kind_file)
            "tool_result" -> ctx.getString(R.string.artifact_kind_tool)
            else -> ctx.getString(R.string.artifact_kind_upload)
        }

        private val HM = SimpleDateFormat("HH:mm", Locale.getDefault())
        private val MD = SimpleDateFormat("M月d日 HH:mm", Locale.getDefault())

        fun fmtTime(ts: Double): String {
            val d = Date((ts * 1000).toLong())
            val now = Calendar.getInstance()
            val then = Calendar.getInstance().apply { time = d }
            val sameDay = now.get(Calendar.YEAR) == then.get(Calendar.YEAR) &&
                now.get(Calendar.DAY_OF_YEAR) == then.get(Calendar.DAY_OF_YEAR)
            return if (sameDay) HM.format(d) else MD.format(d)
        }
    }

    /** 行。msg 可变：流式输出时原地追加，最后整段替换 */
    class Row(val type: Int, var msg: Msg?, val ts: Double)

    private val rows = ArrayList<Row>()
    private val index = HashMap<Long, Int>()

    // ------------------------------------------------------------ 执行中状态
    //
    // 判断依据只有「还有没有新内容」，服务端没有额外的状态字段可依赖，
    // 也不需要：内容有没有动，客户端自己看得见。
    private val handler = Handler(Looper.getMainLooper())

    /** 还在流式输出的消息 */
    private val live = HashSet<Long>()

    /** 此刻正显示「执行中」的消息 */
    private val thinking = HashSet<Long>()

    /** 每条消息的沉默计时器，chunk 一来就要能取消掉 */
    private val thinkTimers = HashMap<Long, Runnable>()

    /**
     * 被用户点开的长消息。
     * 特意不在 replaceAll 里清空：重连或切后台回来会把列表整个换掉，
     * 这时候把你正在读的那段长文重新收起来，是最烦人的一种「自作主张」。
     */
    private val expanded = HashSet<Long>()

    /**
     * 被点开的过程步骤（消息 id）。默认收起，只显示一行摘要；
     * 和 expanded 一样跨重连保留——正在查的那条命令被自动收回去同样烦人。
     */
    private val workOpen = HashSet<Long>()

    /** 展开到「输出」这一层的单条步骤：消息 id -> 步骤下标 */
    private val openSteps = HashMap<Long, MutableSet<Int>>()

    /**
     * 已经点了「选择」、正在等服务端回话的 ask 消息。
     * 弹层是一次性的，靠它挡住「关了弹层再点一次」造成的重复提交（第二次必然 409）。
     * 答完这条消息会变成纯文本，记账在这里就顺手抹掉。
     */
    private val answering = HashSet<Long>()

    private var dots = 0
    private var ticker: Runnable? = null

    /** 流式光标：chunk 到了亮一下，静默半秒就灭，像打字机 */
    private var cursorOn = true
    private val cursorOff = Runnable {
        cursorOn = false
        for (id in live) index[id]?.let { notifyItemChanged(it, PAYLOAD_TEXT) }
    }

    // ------------------------------------------------------------ 数据

    fun replaceAll(list: List<Msg>) {
        resetStream()
        rows.clear()
        index.clear()
        var lastTs = -1.0
        for (m in list.sortedBy { it.id }) {
            if (lastTs < 0 || m.ts - lastTs > TIME_GAP) rows.add(Row(T_TIME, null, m.ts))
            lastTs = m.ts
            appendRow(m)
        }
        notifyDataSetChanged()
        if (thinking.isNotEmpty()) startTicker()
    }

    fun append(m: Msg) {
        if (index.containsKey(m.id)) return   // bootstrap 和 message 帧撞车时只留一份
        val last = rows.lastOrNull()
        if (last == null || m.ts - last.ts > TIME_GAP) {
            rows.add(Row(T_TIME, null, m.ts))
            notifyItemInserted(rows.size - 1)
        }
        val at = appendRow(m)
        notifyItemInserted(at)
        // 新消息可能让上一条从「组末」变成「组中」，重算它的圆角和间距
        if (at > 0 && (rows[at - 1].type == T_ME || rows[at - 1].type == T_OTHER)) {
            notifyItemChanged(at - 1)
        }
        if (thinking.isNotEmpty()) startTicker()
    }

    /** 撤掉一条本地占位消息（还没拿到服务端 id 的那种）。 */
    fun remove(id: Long) {
        val at = index[id] ?: return
        rows.removeAt(at)
        rebuildIndex()
        notifyDataSetChanged()
    }

    /** 在列表头部插入更早的历史。展开态不能跟着丢，所以 rebuildIndex 不动 expanded。 */
    fun prependOlder(list: List<Msg>) {
        val fresh = list.filter { it.id !in index }.sortedBy { it.id }
        if (fresh.isEmpty()) return

        val firstExisting = rows.firstOrNull { it.msg != null }?.msg
        // replaceAll 会在最前面放一条时间分隔。历史插到它前面之后，这条就重复了，
        // 先拿掉；下面的循环会按新的时间顺序重建分隔线。
        if (rows.firstOrNull()?.type == T_TIME) rows.removeAt(0)

        val add = ArrayList<Row>()
        var prevTs = -1.0
        for (m in fresh) {
            if (prevTs < 0 || m.ts - prevTs > TIME_GAP) add.add(Row(T_TIME, null, m.ts))
            add.add(Row(typeFor(m), m, m.ts))
            prevTs = m.ts
            if (m.live) {
                live.add(m.id)
                thinking.add(m.id)
            }
        }
        if (firstExisting != null && firstExisting.ts - prevTs > TIME_GAP) {
            add.add(Row(T_TIME, null, firstExisting.ts))
        }
        rows.addAll(0, add)
        rebuildIndex()
        notifyDataSetChanged()   // 头部插入会挪动所有行号，itemAnimator 已经关了，整刷最稳
        if (thinking.isNotEmpty()) startTicker()
    }

    private fun rebuildIndex() {
        index.clear()
        rows.forEachIndexed { i, r -> r.msg?.let { index[it.id] = i } }
    }

    private fun typeFor(m: Msg): Int = when {
        m.isArtifact -> T_ART
        m.kind == "system" -> T_SYSTEM
        m.mine -> T_ME
        else -> T_OTHER
    }

    private fun appendRow(m: Msg): Int {
        val type = typeFor(m)
        rows.add(Row(type, m, m.ts))
        val at = rows.size - 1
        index[m.id] = at
        // 刚派下去的消息：先按执行中状态显示，不用等满 1.5 秒——这时候它一定是空的
        if (m.live) {
            live.add(m.id)
            thinking.add(m.id)
        }
        return at
    }

    /** 流式：chunk 追加，final 整段替换。id 找不到就忽略（可能是开 App 之前就在跑的） */
    fun updateText(id: Long, text: String, append: Boolean) {
        val at = index[id] ?: return
        val row = rows[at]
        val old = row.msg ?: return
        val next = if (append) old.content + text else text
        if (next == old.content) return
        row.msg = old.copy(content = next)
        live.add(id)
        dropThink(id)                 // 有正文了，动画先撤
        cursorOn = true
        handler.removeCallbacks(cursorOff)
        handler.postDelayed(cursorOff, 500)
        notifyItemChanged(at, PAYLOAD_TEXT)
        armThink(id)                  // 再沉默 1.5 秒又会亮：它可能在想下一句
    }

    /** 收到 final：换成服务端定的格式和过程步骤，普通重绑（要重建富文本视图） */
    fun finish(id: Long, text: String, fmt: String, steps: List<Step>) {
        val at = index[id] ?: return
        val old = rows[at].msg ?: return
        live.remove(id)
        thinkTimers.remove(id)?.let { handler.removeCallbacks(it) }
        thinking.remove(id)
        handler.removeCallbacks(cursorOff)
        cursorOn = false
        // live 一起改掉：这条已经说完了，下次重绑不该再挂执行中状态
        rows[at].msg = old.copy(content = text, fmt = fmt, steps = steps, live = false)
        notifyItemChanged(at)
    }

    fun clear() {
        resetStream()
        rows.clear()
        index.clear()
        notifyDataSetChanged()
    }

    // ------------------------------------------------------------ 执行中状态实现

    /** 列表整个换掉时，旧消息的计时器和状态都要作废，否则会去戳已经不存在的行 */
    private fun resetStream() {
        thinkTimers.values.forEach { handler.removeCallbacks(it) }
        thinkTimers.clear()
        live.clear()
        thinking.clear()
        handler.removeCallbacks(cursorOff)
        cursorOn = true
        ticker?.let { handler.removeCallbacks(it) }
        ticker = null
    }

    /** 「执行中」后面三个点逐个亮，比一行省略号更像在干活 */
    private fun thinkLabel(): CharSequence {
        val sb = SpannableStringBuilder("执行中 ")
        val phase = dots % 3
        for (i in 0 until 3) {
            val start = sb.length
            sb.append("●")
            val alpha = if (i == phase) 0xFF else 0x45
            sb.setSpan(
                ForegroundColorSpan((alpha shl 24) or 0x8A8F99),
                start, sb.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE
            )
        }
        return sb
    }

    /** 静默地收起（不触发重绑），调用方一般紧接着就会整行刷新 */
    private fun dropThink(id: Long) {
        thinkTimers.remove(id)?.let { handler.removeCallbacks(it) }
        thinking.remove(id)
    }

    private fun armThink(id: Long) {
        thinkTimers.remove(id)?.let { handler.removeCallbacks(it) }
        val r = Runnable { markThink(id) }
        thinkTimers[id] = r
        handler.postDelayed(r, THINK_AFTER)
    }

    private fun markThink(id: Long) {
        thinkTimers.remove(id)
        if (id !in live) return
        val at = index[id] ?: return
        if (!thinking.add(id)) return
        notifyItemChanged(at, PAYLOAD_THINK)
        startTicker()
    }

    /** 点点在动。没有动画的「执行中」和卡死长得一样，这个循环就是用来区分两者的 */
    private fun startTicker() {
        if (ticker != null) return
        val r = object : Runnable {
            override fun run() {
                if (thinking.isEmpty()) {
                    ticker = null
                    return
                }
                dots++
                for (id in thinking) index[id]?.let { notifyItemChanged(it, PAYLOAD_THINK) }
                handler.postDelayed(this, THINK_TICK)
            }
        }
        ticker = r
        handler.postDelayed(r, THINK_TICK)
    }

    // ------------------------------------------------------------ 绑定

    override fun getItemCount(): Int = rows.size

    override fun getItemViewType(position: Int): Int = rows[position].type

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): RecyclerView.ViewHolder {
        val inf = LayoutInflater.from(parent.context)
        return when (viewType) {
            T_TIME -> TimeVH(inf.inflate(R.layout.item_time, parent, false))
            T_SYSTEM -> SystemVH(inf.inflate(R.layout.item_msg_system, parent, false))
            T_ME -> MsgVH(inf.inflate(R.layout.item_msg_me, parent, false), mine = true)
            T_ART -> ArtVH(inf.inflate(R.layout.item_artifact, parent, false))
            else -> MsgVH(inf.inflate(R.layout.item_msg_other, parent, false), mine = false)
        }
    }

    override fun onBindViewHolder(holder: RecyclerView.ViewHolder, position: Int) {
        bind(holder, rows[position])
    }

    override fun onBindViewHolder(
        holder: RecyclerView.ViewHolder,
        position: Int,
        payloads: MutableList<Any>,
    ) {
        val m = rows[position].msg
        if (payloads.contains(PAYLOAD_TEXT) && m != null && holder is MsgVH) {
            // 只改字，不动头像和名字：流式输出时每条 chunk 都走这里。
            // 流式阶段一律纯文本——markdown 这时候还是半截的（``` 没闭合），
            // 边收边渲染会让整块样式反复横跳。
            holder.rich.visibility = View.GONE
            holder.bubble.visibility = View.VISIBLE
            // 流式阶段不折叠：用户看的就是结尾那几行，收起来等于看不到它在干活。
            // 但必须显式复位——ViewHolder 是从上一条折起来的长消息复用来的，
            // 不复位就会继承那个 maxLines，正在输出的内容只露出前 24 行。
            holder.bubble.maxLines = Int.MAX_VALUE
            holder.bubble.ellipsize = null
            holder.fold.visibility = View.GONE
            holder.bubble.text = display(m)
            applyThink(holder, m)
            return
        }
        if (payloads.contains(PAYLOAD_THINK) && m != null && holder is MsgVH) {
            applyThink(holder, m)
            return
        }
        bind(holder, rows[position])
    }

    private fun bind(holder: RecyclerView.ViewHolder, row: Row) {
        when (holder) {
            is TimeVH -> holder.text.text = fmtTime(row.ts)
            is SystemVH -> holder.text.text = row.msg?.content.orEmpty()
            is ArtVH -> {
                val m = row.msg ?: return
                val a = m.artifact
                if (a == null || a.id.isEmpty()) {
                    holder.name.text = holder.itemView.context.getString(R.string.artifact_expired)
                    holder.meta.text = ""
                    holder.thumb.visibility = View.GONE
                    holder.download.visibility = View.GONE
                    holder.preview.visibility = View.GONE
                    return
                }
                holder.name.text = a.name
                val ctx = holder.itemView.context
                holder.meta.text = listOfNotNull(
                    kindLabel(ctx, a.kind), sizeText(a.size),
                    a.agentId.ifBlank { null },
                ).joinToString(" · ")
                holder.download.setOnClickListener { onArtifact(a, false) }
                holder.preview.visibility = if (a.previewable) View.VISIBLE else View.GONE
                holder.preview.text = ctx.getString(
                    if (a.isImage) R.string.artifact_large else R.string.artifact_preview)
                holder.preview.setOnClickListener { onArtifact(a, true) }

                if (a.isImage) {
                    holder.thumb.visibility = View.VISIBLE
                    holder.thumb.setImageDrawable(null)
                    holder.thumb.tag = a.id       // 防止复用的行拿到上一张图
                    onThumb(a, holder.thumb)
                    holder.thumb.setOnClickListener { onArtifact(a, true) }
                } else {
                    holder.thumb.visibility = View.GONE
                }
            }
            is MsgVH -> {
                val m = row.msg ?: return
                val pos = holder.bindingAdapterPosition
                val first = pos < 0 || !sameGroup(neighborMsg(pos, -1), m)
                val last = pos < 0 || !sameGroup(m, neighborMsg(pos, 1))
                val ctx = holder.itemView.context

                // 组内第一条才写名字。连续说话时不重复——同一列对齐本身
                // 就已经说明是同一个人的后续。
                holder.name?.text = m.sender
                holder.name?.visibility = if (first) View.VISIBLE else View.GONE

                // 组内收紧、组间留白：一眼能看出哪几条是同一个人连着说的
                holder.itemView.setPaddingRelative(
                    dp(ctx, 16f),
                    dp(ctx, if (first) 10f else 3f),
                    dp(ctx, 16f),
                    dp(ctx, if (last) 10f else 3f)
                )
                holder.wrap.background = bubbleBg(ctx, m.mine)
                // 本地占位气泡还没拿到服务端回执：压暗一点，表示「在发」
                holder.wrap.alpha = if (m.id < 0) 0.65f else 1f

                holder.wrap.setOnLongClickListener {
                    onLongPress(m)
                    true
                }
                holder.fold.setOnClickListener { toggleFold(m) }
                render(holder, m)
            }
        }
    }

    /** 找上一条/下一条消息行。时间分隔、系统提示跳过；artifact 会打断分组 */
    private fun neighborMsg(pos: Int, dir: Int): Msg? {
        var i = pos + dir
        while (i in rows.indices) {
            when (rows[i].type) {
                T_ME, T_OTHER -> return rows[i].msg
                T_TIME, T_SYSTEM -> i += dir
                else -> return null
            }
        }
        return null
    }

    /** 同一个人、3 分钟内算一组 */
    private fun sameGroup(a: Msg?, b: Msg?): Boolean {
        if (a == null || b == null) return false
        if (a.sender != b.sender) return false
        return kotlin.math.abs(b.ts - a.ts) <= GROUP_GAP
    }

    /**
     * 消息背景。
     *
     * 自己那侧：16dp 圆角纯色块（一档比画布深的灰），不做连体圆角——
     * 连着说几条时每块各自独立更干净，也更接近 t3code 的样子。
     * agent 那侧：完全透明。正文直接铺在画布上，和过程步骤同一条左基线。
     */
    private fun bubbleBg(ctx: Context, mine: Boolean): GradientDrawable {
        val g = GradientDrawable()
        if (!mine) {
            g.setColor(Color.TRANSPARENT)
            return g
        }
        g.cornerRadius = dp(ctx, 16f).toFloat()
        g.setColor(ContextCompat.getColor(ctx, R.color.bubble_me))
        return g
    }

    /**
     * 正文渲染。
     *
     * fmt=markdown 的走富文本：文字块一个 TextView，代码块一个可横滚的等宽视图。
     * 其余一律原样贴纯文本——包括流式中的占位消息（它还没有 fmt）。
     *
     * 长消息在这里折叠。折叠态是「按预算渲染前一段」，不是改数据：
     * m.content 和数据库里始终是全文，点「展开全文」重绑一次就把剩下的补上。
     */
    /**
     * 「等你选择」的渲染：题面 + 一个「选择（N 项）」入口，选项放进下方弹层。
     *
     * 为什么不再把选项摊在气泡里：两三个还能看，五六个就把气泡撑成一面墙，
     * 长选项在窄气泡里还会折成两三行。而这一步 agent 是停住等着的，整行可点
     * 比一排小胶囊好按得多。
     *
     * 选项按服务端给的顺序排，点第几个就回第几个——不传文字，避免「选项里
     * 有相同文字」时两边对不上。答案回来后服务端会把这条消息改成纯文本
     * （带「→ 已选择：X」），走的是同一条 final 通路，入口自然就没了。
     */
    private fun renderAsk(h: MsgVH, m: Msg) {
        h.fold.visibility = View.GONE
        h.think.visibility = View.GONE
        h.bubble.visibility = View.GONE
        h.rich.visibility = View.VISIBLE
        h.rich.removeAllViews()

        val ctx = h.itemView.context
        h.rich.addView(MdRender.textView(ctx, MdRender.span(m.content)))
        if (m.options.isEmpty()) return

        val sent = m.id in answering
        val entry = TextView(ctx)
        entry.text = if (sent) ctx.getString(R.string.ask_entry_sent)
        else ctx.getString(R.string.ask_entry, m.options.size)
        entry.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
        entry.setTextColor(ContextCompat.getColor(ctx, R.color.brand))
        entry.background = ContextCompat.getDrawable(ctx, R.drawable.bg_ask_entry)
        entry.isEnabled = !sent
        entry.alpha = if (sent) 0.55f else 1f
        val padH = dp(ctx, 14f)
        val padV = dp(ctx, 7f)
        entry.setPadding(padH, padV, padH, padV)
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(ctx, 7f)
        entry.layoutParams = lp
        entry.setOnClickListener { showAskSheet(ctx, m) }
        h.rich.addView(entry)
    }

    /**
     * 权限审批：题面 + 两个按钮。允许/拒绝都只发一次（点了就先关按钮），
     * 服务端会把这条消息改成「已批准/已拒绝」并推 final，届时整条重绘。
     */
    private fun renderApproval(h: MsgVH, m: Msg) {
        h.fold.visibility = View.GONE
        h.think.visibility = View.GONE
        h.bubble.visibility = View.GONE
        h.rich.visibility = View.VISIBLE
        h.rich.removeAllViews()

        val ctx = h.itemView.context
        h.rich.addView(MdRender.textView(ctx, MdRender.span(m.content)))
        if (!m.approvalPending) return   // 已处理：服务端会把它改成 plain，这里是兜底

        val row = LinearLayout(ctx)
        row.orientation = LinearLayout.HORIZONTAL
        val padH = dp(ctx, 12f)
        val padV = dp(ctx, 7f)
        val allow = TextView(ctx)
        allow.text = "允许"
        allow.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
        allow.setTextColor(Color.WHITE)
        allow.background = ContextCompat.getDrawable(ctx, R.drawable.bg_send)
        allow.setPadding(padH, padV, padH, padV)
        allow.isClickable = true
        allow.setOnClickListener {
            row.removeAllViews()
            onApprove(m.id, true)
        }
        val deny = TextView(ctx)
        deny.text = "拒绝"
        deny.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
        deny.setTextColor(ContextCompat.getColor(ctx, R.color.sub))
        deny.background = ContextCompat.getDrawable(ctx, R.drawable.bg_input)
        deny.setPadding(padH, padV, padH, padV)
        deny.isClickable = true
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        lp.marginStart = dp(ctx, 8f)
        deny.layoutParams = lp
        deny.setOnClickListener {
            row.removeAllViews()
            onApprove(m.id, false)
        }
        row.addView(allow)
        row.addView(deny)
        h.rich.addView(row)
    }

    /**
     * 选项弹层。底部升起、带蒙层，点空白/取消就关，什么都不发。
     * 选中一行立刻关掉弹层再回传——弹层留在上面会让人以为还没提交。
     */
    private fun showAskSheet(ctx: Context, m: Msg) {
        val view = LayoutInflater.from(ctx).inflate(R.layout.sheet_ask, null)
        val hint = view.findViewById<TextView>(R.id.askHint)
        hint.text = ctx.getString(R.string.ask_hint)
        val box = view.findViewById<LinearLayout>(R.id.askOpts)

        val dlg = BottomSheetDialog(ctx)
        dlg.setContentView(view)
        // Material 自己的底板是白方块，会把我们圆好的上圆角盖掉，换成同一个形状
        dlg.findViewById<View>(com.google.android.material.R.id.design_bottom_sheet)
            ?.setBackgroundResource(R.drawable.bg_sheet)

        for ((i, label) in m.options.withIndex()) {
            val row = TextView(ctx)
            row.text = label
            row.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            row.setTextColor(ContextCompat.getColor(ctx, R.color.ink))
            row.setLineSpacing(dp(ctx, 3f).toFloat(), 1f)
            row.background = ContextCompat.getDrawable(ctx, R.drawable.bg_sheet_item)
            row.setPadding(dp(ctx, 12f), dp(ctx, 14f), dp(ctx, 12f), dp(ctx, 14f))
            row.isClickable = true
            row.isFocusable = true
            row.layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            )
            row.setOnClickListener {
                dlg.dismiss()
                submitAnswer(m, i)
            }
            box.addView(row)
        }

        view.findViewById<View>(R.id.askCancel).setOnClickListener { dlg.dismiss() }

        // 选项一多（或单条特别长）就把滚动区封顶在屏幕一半，
        // 否则「取消」会被顶到屏幕外，看着像关不掉。
        // 用 doOnLayout 而不是 post：post 可能在第一次布局之前就跑，量到的还是 0。
        val scroll = view.findViewById<View>(R.id.askScroll)
        scroll.doOnLayout {
            val cap = (ctx.resources.displayMetrics.heightPixels * 0.5f).toInt()
            if (scroll.height > cap) {
                scroll.layoutParams = scroll.layoutParams.apply { height = cap }
            }
        }
        dlg.show()
    }

    /**
     * 回传选择。先记账再发：网慢时连点两下会发两次，第二次必然 409，
     * 用户看到「已过期」只会更困惑。失败由 MainActivity 调 rebind，
     * rebind 会把这条从账上抹掉，入口重新变可点。
     */
    private fun submitAnswer(m: Msg, choice: Int) {
        if (!answering.add(m.id)) return
        onAnswer(m, choice)
    }

    private fun dp(ctx: Context, v: Float): Int =
        (v * ctx.resources.displayMetrics.density + 0.5f).toInt()

    /** 让某条消息整条重绑一次（选项点失败后把入口恢复可点） */
    fun rebind(id: Long) {
        answering.remove(id)
        index[id]?.let { notifyItemChanged(it) }
    }

    private fun render(h: MsgVH, m: Msg) {
        val folded = shouldFold(m) && m.id !in expanded
        applyFoldRow(h, m, folded)
        // 过程步骤独立于正文：先摆它，再摆这次说的话。
        renderWork(h, m)

        // 「等你选择」：题面 + 一个入口，选项在下方弹层里。
        // agent 这时候是停住的，不给他点，任务就一直挂在「执行中」。
        if (m.isAsk) {
            renderAsk(h, m)
            return
        }
        // 权限审批：允许 / 拒绝，走 /api/approve。和 ask 一样是「等人点一下」。
        if (m.isApproval) {
            renderApproval(h, m)
            return
        }
        // 已经不是 ask 了（服务端把答案写回正文）：这笔账到此为止
        answering.remove(m.id)

        if (!m.isMarkdown && !MdRender.hasImage(m.content)) {
            h.rich.visibility = View.GONE
            h.rich.removeAllViews()
            h.bubble.visibility = View.VISIBLE
            // 必须两只分支都显式设：ViewHolder 会被复用，上一任的 maxLines 会留下来
            h.bubble.maxLines = if (folded) FOLD_LINES else Int.MAX_VALUE
            h.bubble.ellipsize = if (folded) TextUtils.TruncateAt.END else null
            h.bubble.text = display(m)
            applyThink(h, m)
            // 行数阈值只是「值得看一眼」的预判：真的被 maxLines 截到了才留按钮，
            // 否则点「展开全文」看到的是一模一样的正文。
            if (folded) hideFoldIfNotClipped(h, m)
            return
        }

        h.think.visibility = View.GONE
        h.bubble.visibility = View.GONE
        h.rich.visibility = View.VISIBLE
        h.rich.removeAllViews()

        val ctx = h.itemView.context
        // 折叠时按字数给预算，用完就停。代码块可能一上来就顶满，take() 截一半没关系：
        // 这只是一次预览，展开会从全文重新渲染。
        // 预算不能是「全文减一点点」：1225 字的正文只藏 25 字，展开看着像没反应。
        var budget = if (folded) previewBudget(m.content.length) else Int.MAX_VALUE
        for (b in MdRender.split(m.content)) {
            when (b.kind) {
                MdRender.KIND_CODE -> {
                    // 代码块不按字数截断：折叠时给「N 行」卡片，展开后整块显示
                    h.rich.addView(MdRender.codeView(ctx, b.lang, b.text, folded) { toggleFold(m) })
                    budget -= b.text.length
                }
                MdRender.KIND_TABLE -> {
                    h.rich.addView(MdRender.tableView(ctx, b.text))
                    budget -= 120
                }
                MdRender.KIND_RULE -> h.rich.addView(MdRender.ruleView(ctx))
                MdRender.KIND_IMAGE -> {
                    if (budget <= 0) break
                    // 一张图占掉约 160 字的位置：折叠预览里它比一段字占地方得多，
                    // 不算预算的话「预览三行」会变成半屏图。
                    budget -= 160
                    val iv = MdRender.imageView(ctx)
                    // 复用行必须按地址认领：否则滑回去会看到上一张图
                    iv.tag = b.text
                    iv.contentDescription = b.lang.ifBlank {
                        ctx.getString(R.string.artifact_thumb_desc)
                    }
                    iv.setOnClickListener { onImageOpen(b.text, iv) }
                    h.rich.addView(iv)
                    onImage(b.text, iv)
                }
                else -> {
                    if (budget <= 0) break
                    val body = if (b.text.length > budget) b.text.take(budget) else b.text
                    budget -= b.text.length
                    if (body.isNotBlank()) {
                        h.rich.addView(MdRender.textView(ctx, MdRender.span(body)))
                    }
                }
            }
        }
    }

    /**
     * 过程步骤的三级展开。
     *
     * 摘要这一层永远是「N 步 · N 条命令 · N 个文件」这样一行，点开才是逐条，
     * 再点某一条才出它的输出。步骤多的时候（跑测试、改一堆文件）默认全摊开
     * 会把一条消息撑成三屏，而九成时候人只想知道「大概干了什么」。
     *
     * 只重建 workHost，不整行重绑：切一层就重算一遍 markdown 太浪费了。
     */
    private fun renderWork(h: MsgVH, m: Msg) {
        if (m.steps.isEmpty()) {
            h.workHost.visibility = View.GONE
            h.workHost.removeAllViews()
            return
        }
        val items = WorkLog.items(m.steps)
        if (items.isEmpty()) {
            h.workHost.visibility = View.GONE
            h.workHost.removeAllViews()
            return
        }
        val ctx = h.itemView.context
        h.workHost.visibility = View.VISIBLE
        h.workHost.removeAllViews()
        // 还在跑就默认展开：这时候用户最想知道的是「卡在哪一步」
        val open = m.id in workOpen || WorkLog.isRunning(items)
        h.workHost.addView(
            WorkLogView.build(
                ctx, items, open, openSteps[m.id] ?: emptySet(),
                onToggle = {
                    if (!workOpen.remove(m.id)) workOpen.add(m.id)
                    renderWork(h, m)
                    h.itemView.requestLayout()
                },
                onStep = { i ->
                    val set = openSteps.getOrPut(m.id) { HashSet() }
                    if (!set.remove(i)) set.add(i)
                    renderWork(h, m)
                    h.itemView.requestLayout()
                },
                onArtifact = onArtifact,
            )
        )
    }

    /** 要不要折叠。行数和字数任一超了就算长——两种长法不一样，见 FOLD_CHARS 的注释 */
    private fun shouldFold(m: Msg): Boolean {
        val t = m.content
        if (t.length > FOLD_CHARS) return true
        var n = 0
        for (c in t) if (c == '\n' && ++n >= FOLD_LINES) return true
        return false
    }

    /**
     * 折叠预览的字数预算。
     *
     * 上限还是 FOLD_CHARS，但不超过全文的 3/5——保证「展开」至少能多看到四成。
     * 之前直接用 1200 当预算：正文 1225 字时折叠只少显示 25 字，点开肉眼看不出
     * 变化，用户会以为按钮没反应。
     */
    private fun previewBudget(len: Int): Int =
        minOf(FOLD_CHARS, maxOf(400, len * 3 / 5))

    /**
     * 纯文本的折叠是 maxLines 截断。只有真的截到了（最后一行有省略号）才留按钮，
     * 否则正文本来就没超，按钮点了也不会有任何变化。
     *
     * post 到布局之后再做判断；tag 防复用——等回调跑起来时这一行可能已经绑给
     * 别的消息了。
     */
    private fun hideFoldIfNotClipped(h: MsgVH, m: Msg) {
        h.fold.tag = m.id
        h.bubble.post {
            if (h.fold.tag != m.id) return@post
            if (m.id in expanded) return@post
            val lay = h.bubble.layout ?: return@post
            val cut = lay.lineCount >= FOLD_LINES &&
                lay.getEllipsisCount(lay.lineCount - 1) > 0
            if (!cut) h.fold.visibility = View.GONE
        }
    }

    /** 折叠行的显示与文案。和正文分开，切展开/收起时只改这一行，不用重算别的 */
    private fun applyFoldRow(h: MsgVH, m: Msg, folded: Boolean) {
        val long = shouldFold(m)
        h.fold.visibility = if (long) View.VISIBLE else View.GONE
        if (!long) return
        h.fold.text =
            if (folded) "展开全文（${"%,d".format(m.content.length)} 字）" else "收起"
    }

    private fun toggleFold(m: Msg) {
        if (!expanded.remove(m.id)) expanded.add(m.id)
        index[m.id]?.let { notifyItemChanged(it) }
    }

    /**
     * 执行中状态。
     *
     * 一个字都没有的时候把气泡藏起来，只留动画——否则会出现「一个空盒子」
     * 加上下面一行灰字，看着像渲染坏了。有正文就只加动画，气泡不动。
     */
    private fun applyThink(h: MsgVH, m: Msg) {
        val on = m.id in thinking && !m.isMarkdown
        h.think.visibility = if (on) View.VISIBLE else View.GONE
        if (on) h.think.text = thinkLabel()
        if (!m.isMarkdown) {
            h.bubble.visibility = if (on && m.content.isEmpty()) View.GONE else View.VISIBLE
        }
    }

    /** agent 正在跑、还一个字没出的时候给个占位，不然是个空气泡 */
    private fun display(m: Msg): String {
        val base = if (m.content.isEmpty() && m.kind == "agent") "…" else m.content
        // 流式时在末尾挂一个光标；灭的时候用等宽空格占位，避免整行文字左右跳
        return if (m.id in live) base + (if (cursorOn) " ▍" else "   ") else base
    }

    class TimeVH(v: View) : RecyclerView.ViewHolder(v) {
        val text: TextView = v.findViewById(R.id.time)
    }

    class SystemVH(v: View) : RecyclerView.ViewHolder(v) {
        val text: TextView = v.findViewById(R.id.text)
    }

    class ArtVH(v: View) : RecyclerView.ViewHolder(v) {
        val thumb: ImageView = v.findViewById(R.id.artThumb)
        val name: TextView = v.findViewById(R.id.artName)
        val meta: TextView = v.findViewById(R.id.artMeta)
        val download: TextView = v.findViewById(R.id.artDownload)
        val preview: TextView = v.findViewById(R.id.artPreview)
    }

    class MsgVH(v: View, mine: Boolean) : RecyclerView.ViewHolder(v) {
        /** 自己那侧有背景块；agent 那侧背景透明，正文直接铺满 */
        val wrap: View = v.findViewById(R.id.bubbleWrap)
        /** 过程步骤，在正文上方 */
        val workHost: LinearLayout = v.findViewById(R.id.workHost)
        val bubble: TextView = v.findViewById(R.id.bubble)
        val rich: LinearLayout = v.findViewById(R.id.rich)
        val think: TextView = v.findViewById(R.id.think)
        val fold: TextView = v.findViewById(R.id.fold)
        val name: TextView? = if (mine) null else v.findViewById(R.id.name)
    }
}
