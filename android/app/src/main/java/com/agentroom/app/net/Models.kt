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
) {
    val mine: Boolean get() = sender == "me"
    val isSystem: Boolean get() = kind == "system"
    val isMarkdown: Boolean get() = fmt == "markdown"
}

/** 一步过程记录。type: command / file / reasoning / tool */
data class Step(
    val type: String,
    val title: String,
    val detail: String,
    val exitCode: Int?,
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
        steps = steps(o.opt("meta")),
    )

    /** meta 可能是对象，也可能是服务端原样存的 JSON 字符串，两种都要认。 */
    fun steps(meta: Any?): List<Step> {
        val obj = when (meta) {
            is JSONObject -> meta
            is String -> if (meta.isBlank()) null else runCatching { JSONObject(meta) }.getOrNull()
            else -> null
        } ?: return emptyList()
        return stepList(obj.optJSONArray("steps"))
    }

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
                )
            )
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
