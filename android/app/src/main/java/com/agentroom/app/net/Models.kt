package com.agentroom.app.net

import org.json.JSONArray
import org.json.JSONObject

/** 一条消息。kind: user / agent / system；sender: me / codex / workbuddy / antigravity */
data class Msg(
    val id: Long,
    val ts: Double,
    val sender: String,
    val kind: String,
    val content: String,
    /** content 的格式：markdown / plain。服务端说了算，别在客户端靠猜。 */
    val fmt: String = "plain",
    /** 过程步骤（命令、文件改动、思考），已是一条条待折叠的条目 */
    val steps: List<Step> = emptyList(),
    /**
     * 还在流式输出（服务端 meta.stream）。
     * 重连或冷启动时靠它把「这条还没说完」认出来——只看 content 是不是空的会误判
     * 一条真的没有输出的旧消息。
     */
    val live: Boolean = false,
    /** 产物消息：文件本体不进 WS 帧，这里只有 id 和展示信息 */
    val artifact: Artifact? = null,
    /**
     * 「等你选择」这条消息的选项（fmt == "ask" 时才非空）。
     * 顺序就是服务端给 agent 看的顺序，回传时只回序号。
     */
    val options: List<String> = emptyList(),
    /** 结构化选项：label / description / preview。空时退回用 options 显示 */
    val askDetails: List<AskOption> = emptyList(),
    val askMultiSelect: Boolean = false,
    val askAllowCustom: Boolean = true,
    val askDismissible: Boolean = true,
    /** 权限审批：fmt=="approval" 时带任务号；已批准/拒绝后 decision 非空 */
    val approvalTask: String = "",
    val approvalMode: String = "",
    val approvalDecision: String = "",
    val approvalReason: String = "",
    /** 服务端 task_id：长按「看这一轮改动」要用 */
    val taskId: String = "",
) {
    val mine: Boolean get() = sender == "me"
    val isSystem: Boolean get() = kind == "system"
    val isArtifact: Boolean get() = kind == "artifact"
    val isMarkdown: Boolean get() = fmt == "markdown"
    /** 需要人来点一下：题面 + 选项已经推过来了，agent 正卡在这里等 */
    val isAsk: Boolean get() = fmt == "ask"
    /** 权限请求：显示「允许 / 拒绝」，点完走 /api/approve */
    val isApproval: Boolean get() = fmt == "approval"
    val approvalPending: Boolean get() = isApproval && approvalDecision.isEmpty()
}

/** 一道选择题的选项：标题 + 可选描述 + 可选 Markdown 预览 */
data class AskOption(
    val label: String,
    val description: String = "",
    val preview: String = "",
)

/** 产物。文件按 id 存在服务端，手机点下载/预览时才去取。 */
data class Artifact(
    val id: String,
    val name: String,
    val mime: String,
    val size: Long,
    val kind: String,
    val agentId: String,
    val taskId: String,
) {
    val isImage: Boolean get() = mime in IMAGE_TYPES
    val previewable: Boolean get() = mime in PREVIEW_TYPES || isImage

    companion object {
        private val PREVIEW_TYPES = setOf(
            "text/plain", "application/json", "text/markdown", "text/csv")
        private val IMAGE_TYPES = setOf(
            "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp")

        fun from(o: JSONObject) = Artifact(
            id = o.optString("id", ""),
            name = o.optString("name", "附件"),
            mime = o.optString("mime", ""),
            size = o.optLong("size", 0),
            kind = o.optString("kind", ""),
            agentId = o.optString("agent_id", ""),
            taskId = o.optString("task_id", ""),
        )
    }
}

/** 一步过程记录。type: command / file / reasoning / tool */
data class Step(
    val type: String,
    val title: String,
    val detail: String,
    val exitCode: Int?,
    val artifact: Artifact? = null,
    val artifacts: List<Artifact> = emptyList(),
    /**
     * 服务端给的原始状态（in_progress / completed / failed…）。
     * 各驱动写法不统一，只当线索用：有 exit_code 时以它为准，
     * 见 WorkLog.stateOf。空串表示服务端没给。
     */
    val status: String = "",
)

/** 群成员。status: online / working / idle / offline */
data class Agent(
    val id: String,
    val name: String,
    val status: String,
    val activity: String,
    val sessionLabel: String,
)

object Json {

    fun msg(o: JSONObject) = Msg(
        id = o.optLong("id"),
        ts = o.optDouble("ts", 0.0),
        sender = o.optString("sender", ""),
        kind = o.optString("kind", "agent"),
        content = o.optString("content", ""),
        fmt = o.optString("fmt", "plain").ifEmpty { "plain" },
        steps = stepList(metaObj(o.opt("meta"))?.optJSONArray("steps")),
        live = metaObj(o.opt("meta"))?.optBoolean("stream", false) ?: false,
        artifact = metaObj(o.opt("meta"))?.optJSONObject("artifact")?.let { Artifact.from(it) },
        options = strList(metaObj(o.opt("meta"))?.optJSONArray("options")),
        askDetails = askOptions(metaObj(o.opt("meta"))?.optJSONArray("details")),
        askMultiSelect = metaObj(o.opt("meta"))?.optBoolean("multiSelect", false) ?: false,
        askAllowCustom = metaObj(o.opt("meta"))?.optBoolean("allowCustomAnswer", true) ?: true,
        askDismissible = metaObj(o.opt("meta"))?.optBoolean("dismissible", true) ?: true,
        approvalTask = metaObj(o.opt("meta"))?.optString("task", "") ?: "",
        approvalMode = metaObj(o.opt("meta"))?.optString("mode", "") ?: "",
        approvalDecision = metaObj(o.opt("meta"))?.optString("decision", "") ?: "",
        approvalReason = metaObj(o.opt("meta"))?.optString("reason", "") ?: "",
        taskId = o.optString("task_id", ""),
    )

    /** 结构化选项，坏数据跳过；老服务端没有 details 时返回空，UI 退回 options */
    fun askOptions(arr: JSONArray?): List<AskOption> {
        if (arr == null) return emptyList()
        val out = ArrayList<AskOption>(arr.length())
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            val label = o.optString("label", "")
            if (label.isEmpty()) continue
            out.add(AskOption(label, o.optString("description", ""), o.optString("preview", "")))
        }
        return out
    }

    /** 字符串数组（选项、标签这类），脏数据直接跳过，不影响整条消息 */
    fun strList(arr: JSONArray?): List<String> {
        if (arr == null) return emptyList()
        val out = ArrayList<String>(arr.length())
        for (i in 0 until arr.length()) {
            val s = arr.optString(i, "")
            if (s.isNotBlank()) out.add(s)
        }
        return out
    }

    /** meta 可能是对象，也可能是服务端原样存的 JSON 字符串，两种都要认。 */
    fun metaObj(meta: Any?): JSONObject? = when (meta) {
        is JSONObject -> meta
        is String -> if (meta.isBlank()) null else runCatching { JSONObject(meta) }.getOrNull()
        else -> null
    }

    fun steps(meta: Any?): List<Step> =
        stepList(metaObj(meta)?.optJSONArray("steps"))

    /** final 帧直接带 steps 数组，和历史消息里 meta.steps 走同一套解析 */
    fun stepList(arr: JSONArray?): List<Step> {
        if (arr == null) return emptyList()
        val out = ArrayList<Step>(arr.length())
        for (i in 0 until arr.length()) {
            val s = arr.optJSONObject(i) ?: continue
            out.add(
                Step(
                    type = s.optString("type", ""),
                    title = s.optString("title", ""),
                    detail = s.optString("detail", ""),
                    exitCode = if (s.has("exit_code")) s.optInt("exit_code") else null,
                    artifact = s.optJSONObject("artifact")?.let { Artifact.from(it) },
                    artifacts = artList(s.optJSONArray("artifacts")),
                    status = s.optString("status", ""),
                )
            )
        }
        return out
    }

    fun artList(arr: JSONArray?): List<Artifact> {
        if (arr == null) return emptyList()
        val out = ArrayList<Artifact>(arr.length())
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            out.add(Artifact.from(o))
        }
        return out
    }

    fun msgs(arr: JSONArray?): List<Msg> {
        if (arr == null) return emptyList()
        val out = ArrayList<Msg>(arr.length())
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            out.add(msg(o))
        }
        return out
    }

    fun agent(o: JSONObject) = Agent(
        id = o.optString("id", ""),
        name = o.optString("name", o.optString("id", "")),
        status = o.optString("status", "idle"),
        activity = o.optString("activity", ""),
        sessionLabel = o.optString("session_label", ""),
    )

    fun agents(arr: JSONArray?): List<Agent> {
        if (arr == null) return emptyList()
        val out = ArrayList<Agent>(arr.length())
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            out.add(agent(o))
        }
        return out
    }
}
