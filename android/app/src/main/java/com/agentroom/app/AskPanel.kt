package com.agentroom.app

import android.text.Editable
import android.text.TextWatcher
import android.view.LayoutInflater
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import com.agentroom.app.net.Msg
import com.agentroom.app.net.RoomClient

/**
 * t3code 风格的选择题面板：收起是一条胶囊，展开是输入框上方的卡片。
 *
 * 状态机很简单：一次只回合最新的那条 ask（和 t3code 一样），上一题若还没答
 * 就被新题顶掉的情况基本不会发生——agent 停在那儿等你，不会同时问两题。
 * 选中态用一组 Set 存序号，自定义答案单独存，提交时一起回传。
 */
class AskPanel(
    root: View,
    private val client: RoomClient,
    private val onAnswered: (Long) -> Unit,
    private val toast: (String) -> Unit,
) {
    // 这个 id 来自 ask_panel.xml 的根节点。别在 activity_main 的 <include> 上
    // 再写 android:id —— 那会把根节点的 id 换掉，这里拿到 null，面板一显示就崩。
    private val panelRoot: View = root.findViewById(R.id.askPanelRoot)
    private val bar: View = root.findViewById(R.id.askBar)
    private val barTitle: TextView = root.findViewById(R.id.askBarTitle)
    private val barCount: TextView = root.findViewById(R.id.askBarCount)
    private val barArrow: TextView = root.findViewById(R.id.askBarArrow)
    private val card: View = root.findViewById(R.id.askCard)
    private val collapse: View = root.findViewById(R.id.askCollapse)
    private val questions: LinearLayout = root.findViewById(R.id.askQuestions)
    private val submit: TextView = root.findViewById(R.id.askSubmit)
    private val dismiss: TextView = root.findViewById(R.id.askDismiss)

    private var current: Msg? = null
    private val picked = LinkedHashSet<Int>()
    private var custom = ""
    private var sending = false

    init {
        bar.setOnClickListener { if (current != null) expand() }
        collapse.setOnClickListener { collapse() }
        this.dismiss.setOnClickListener { answer(dismiss = true) }
        submit.setOnClickListener { answer(dismiss = false) }
    }

    /** 收到一条新的 ask：显示面板并展开；已答过的（final 之后）不理。 */
    fun show(m: Msg) {
        if (!m.isAsk) return
        if (current?.id == m.id && panelRoot.visibility == View.VISIBLE) {
            // 同一条重绑（比如配置重载）：保留用户已经选了一半的状态
            return
        }
        current = m
        picked.clear()
        custom = ""
        buildOptions()
        panelRoot.visibility = View.VISIBLE
        expand()
    }

    /** 这条 ask 已经被回答（服务端推了 final）：收起面板。 */
    fun clear(id: Long) {
        if (current?.id != id) return
        current = null
        picked.clear()
        custom = ""
        panelRoot.visibility = View.GONE
        card.visibility = View.GONE
    }

    private fun expand() {
        card.visibility = View.VISIBLE
        barArrow.text = "⌄"
    }

    private fun collapse() {
        card.visibility = View.GONE
        barArrow.text = "⌃"
    }

    private fun buildOptions() {
        val m = current ?: return
        questions.removeAllViews()
        val ctx = questions.context
        val opts = m.options
        barCount.text = "${opts.size}"

        val hint = TextView(ctx)
        hint.text = if (m.askMultiSelect) ctx.getString(R.string.ask_multi_hint) else m.content
        hint.setTextSize(android.util.TypedValue.COMPLEX_UNIT_SP, 13f)
        hint.setTextColor(ctx.resources.getColor(R.color.sub))
        hint.setPadding(0, 0, 0, dp(8f))
        questions.addView(hint)

        for ((idx, label) in opts.withIndex()) {
            val detail = m.askDetails.getOrNull(idx)
            val row = LinearLayout(ctx)
            row.orientation = LinearLayout.VERTICAL
            val btn = TextView(ctx)
            btn.text = label
            btn.setTextSize(android.util.TypedValue.COMPLEX_UNIT_SP, 14f)
            btn.setTextColor(ctx.resources.getColor(R.color.ink))
            btn.setPadding(dp(14f), dp(12f), dp(14f), dp(12f))
            btn.minHeight = dp(48f)
            btn.setOnClickListener { toggle(idx, btn) }
            btn.tag = idx   // 拿序号；这一列只有题面板用，不跟缩略图的 tag 撞
            btn.background = ctx.resources.getDrawable(
                if (idx in picked) R.drawable.bg_ask_option else R.drawable.bg_ask_option_idle)
            row.addView(btn)

            if (!detail?.description.isNullOrBlank()) {
                val d = TextView(ctx)
                d.text = detail?.description
                d.setTextSize(android.util.TypedValue.COMPLEX_UNIT_SP, 11.5f)
                d.setTextColor(ctx.resources.getColor(R.color.hint))
                d.setPadding(dp(26f), dp(2f), dp(14f), dp(6f))
                row.addView(d)
            }
            if (!detail?.preview.isNullOrBlank()) {
                val p = TextView(ctx)
                p.text = MdRender.span(detail?.preview ?: "")
                p.setTextSize(android.util.TypedValue.COMPLEX_UNIT_SP, 11.5f)
                p.setTextColor(ctx.resources.getColor(R.color.sub))
                p.setPadding(dp(26f), dp(2f), dp(14f), dp(6f))
                row.addView(p)
            }
            questions.addView(row)
        }

        if (m.askAllowCustom) {
            val box = EditText(ctx)
            box.hint = ctx.getString(R.string.ask_custom_hint)
            box.setTextSize(android.util.TypedValue.COMPLEX_UNIT_SP, 14f)
            box.setBackgroundResource(R.drawable.bg_input)
            box.setPadding(dp(14f), dp(10f), dp(14f), dp(10f))
            box.setText(custom)
            box.addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun afterTextChanged(s: Editable?) { custom = s?.toString().orEmpty() }
            })
            questions.addView(box)
        }

        dismiss.visibility = if (m.askDismissible) View.VISIBLE else View.GONE
    }

    private fun toggle(idx: Int, btn: TextView) {
        val m = current ?: return
        val ctx = btn.context
        if (m.askMultiSelect) {
            if (!picked.add(idx)) picked.remove(idx)
        } else {
            picked.clear()
            picked.add(idx)
        }
        // 整列重建太粗暴（会让自定义输入丢焦点）：只刷这列的背景。
        for (i in 0 until questions.childCount) {
            val child = questions.getChildAt(i)
            if (child is LinearLayout) {
                val head = child.getChildAt(0)
                if (head is TextView && head.tag is Int) {
                    head.background = ctx.resources.getDrawable(
                        if (head.tag as Int in picked)
                            R.drawable.bg_ask_option else R.drawable.bg_ask_option_idle)
                }
            }
        }
        btn.background = ctx.resources.getDrawable(
            if (idx in picked) R.drawable.bg_ask_option else R.drawable.bg_ask_option_idle)
    }

    private fun answer(dismiss: Boolean) {
        val m = current ?: return
        if (sending) return
        if (!dismiss && picked.isEmpty() && custom.isBlank()) {
            toast(panelRoot.context.getString(R.string.ask_need_answer))
            return
        }
        sending = true
        submit.isEnabled = false
        val mid = m.id
        client.answer(mid, if (dismiss) emptyList() else picked.toList(),
                      if (dismiss) "" else custom, dismiss) { err ->
            sending = false
            submit.isEnabled = true
            if (err != null) {
                toast("答案没送出去：$err")
            } else {
                clear(mid)
                onAnswered(mid)
            }
        }
    }

    private fun dp(v: Float): Int =
        (v * panelRoot.resources.displayMetrics.density + 0.5f).toInt()
}
