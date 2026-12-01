package com.agentroom.app

import android.content.res.ColorStateList
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import androidx.recyclerview.widget.RecyclerView
import com.agentroom.app.net.Msg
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
) : RecyclerView.Adapter<RecyclerView.ViewHolder>() {

    companion object {
        const val T_TIME = 0
        const val T_SYSTEM = 1
        const val T_ME = 2
        const val T_OTHER = 3

        /** 比这个间隔久才插一条时间 */
        private const val TIME_GAP = 5 * 60.0

        const val PAYLOAD_TEXT = 1

        /** 头像底色，按名字散列，同一个人永远是同一个颜色 */
        private val PALETTE = intArrayOf(
            0xFF5B8DEF.toInt(), 0xFF00C29A.toInt(), 0xFFF5A623.toInt(),
            0xFF9B59B6.toInt(), 0xFFEF6C57.toInt(), 0xFF3AA6A6.toInt(),
        )

        fun colorFor(key: String): Int =
            PALETTE[Math.floorMod(key.hashCode(), PALETTE.size)]

        fun initial(name: String): String =
            name.trim().take(1).uppercase(Locale.getDefault()).ifEmpty { "?" }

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

    // ------------------------------------------------------------ 数据

    fun replaceAll(list: List<Msg>) {
        rows.clear()
        index.clear()
        var lastTs = -1.0
        for (m in list.sortedBy { it.id }) {
            if (lastTs < 0 || m.ts - lastTs > TIME_GAP) rows.add(Row(T_TIME, null, m.ts))
            lastTs = m.ts
            appendRow(m)
        }
        notifyDataSetChanged()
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
    }

    private fun appendRow(m: Msg): Int {
        val type = when {
            m.kind == "system" -> T_SYSTEM
            m.mine -> T_ME
            else -> T_OTHER
        }
        rows.add(Row(type, m, m.ts))
        val at = rows.size - 1
        index[m.id] = at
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
        notifyItemChanged(at, PAYLOAD_TEXT)
    }

    fun clear() {
        rows.clear()
        index.clear()
        notifyDataSetChanged()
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
        if (payloads.contains(PAYLOAD_TEXT)) {
            // 只改字，不动头像和名字：流式输出时每条 chunk 都走这里
            val m = rows[position].msg
            val bubble = holder.itemView.findViewById<TextView>(R.id.bubble)
            if (m != null && bubble != null) bubble.text = display(m)
            return
        }
        bind(holder, rows[position])
    }

    private fun bind(holder: RecyclerView.ViewHolder, row: Row) {
        when (holder) {
            is TimeVH -> holder.text.text = fmtTime(row.ts)
            is SystemVH -> holder.text.text = row.msg?.content.orEmpty()
            is MsgVH -> {
                val m = row.msg ?: return
                holder.bubble.text = display(m)
                holder.avatar.text = initial(m.sender)
                // 用 tint 而不是 setBackgroundColor：后者会把圆形 drawable 换成纯色方块
                holder.avatar.backgroundTintList = ColorStateList.valueOf(colorFor(m.sender))
                holder.name?.text = m.sender
                holder.bubble.setOnLongClickListener {
                    onLongPress(m)
                    true
                }
            }
        }
    }

    /** agent 正在跑、还一个字没出的时候给个占位，不然是个空气泡 */
    private fun display(m: Msg): String =
        if (m.content.isEmpty() && m.kind == "agent") "…" else m.content

    class TimeVH(v: View) : RecyclerView.ViewHolder(v) {
        val text: TextView = v.findViewById(R.id.time)
    }

    class SystemVH(v: View) : RecyclerView.ViewHolder(v) {
        val text: TextView = v.findViewById(R.id.text)
    }

    class MsgVH(v: View, mine: Boolean) : RecyclerView.ViewHolder(v) {
        val bubble: TextView = v.findViewById(R.id.bubble)
        val avatar: TextView = v.findViewById(R.id.avatar)
        val name: TextView? = if (mine) null else v.findViewById(R.id.name)
    }
}
