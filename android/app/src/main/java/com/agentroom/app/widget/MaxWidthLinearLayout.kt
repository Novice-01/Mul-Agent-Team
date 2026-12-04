package com.agentroom.app.widget

import android.content.Context
import android.util.AttributeSet
import android.widget.LinearLayout
import com.agentroom.app.R

/**
 * 带最大宽度的垂直容器，用来装气泡里的内容（纯文本 / markdown 块 / 代码块 / 步骤）。
 *
 * 为什么上限必须收到容器这一层，而不是留在子视图上：
 * 气泡里既有「一个 TextView 装着整段纯文本」，也有 markdown 那种「一堆块」。
 * TextView 的 maxWidth 只管它自己；markdown 的子视图是 MATCH_PARENT，挂在
 * wrap_content 的气泡上时，父容器会先把整行可用宽度给出去，于是 markdown
 * 消息永远占满一行、纯文本消息按内容收缩——同一个人的话宽窄不一。
 * 流式时窄、结束转成 markdown 那一刻突然变宽，也是同一个原因。
 *
 * 上限收到容器、子视图一律 WRAP_CONTENT，气泡就永远「按内容撑开，最多 maxWidth」。
 */
class MaxWidthLinearLayout @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0,
) : LinearLayout(context, attrs, defStyleAttr) {

    private var maxWidthPx = 0

    init {
        if (attrs != null) {
            val a = context.obtainStyledAttributes(attrs, R.styleable.MaxWidthLinearLayout)
            maxWidthPx = a.getDimensionPixelSize(
                R.styleable.MaxWidthLinearLayout_android_maxWidth, 0
            )
            a.recycle()
        }
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val mode = MeasureSpec.getMode(widthMeasureSpec)
        val available = MeasureSpec.getSize(widthMeasureSpec)
        if (maxWidthPx > 0 && mode != MeasureSpec.UNSPECIFIED && available > maxWidthPx) {
            // 换成 AT_MOST(上限)：子视图按这个宽度折行，容器自己照样按内容收缩，
            // 不会像 EXACTLY 那样把短消息也钉成满宽。
            super.onMeasure(
                MeasureSpec.makeMeasureSpec(maxWidthPx, MeasureSpec.AT_MOST),
                heightMeasureSpec,
            )
            return
        }
        super.onMeasure(widthMeasureSpec, heightMeasureSpec)
    }
}
