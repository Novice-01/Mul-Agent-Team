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
) {
    val mine: Boolean get() = sender == "me"
    val isSystem: Boolean get() = kind == "system"
}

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
    )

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
