package com.agentroom.app

import android.content.Context
import android.net.Uri

/**
 * 服务器地址和口令，存在 SharedPreferences 里。
 *
 * 只存这两样东西——聊天记录、任务这些都在服务端的 SQLite 里，
 * App 本身不落任何业务数据，卸载重装只要重新填地址和口令。
 */
class ServerConfig(context: Context) {

    private val sp = context.getSharedPreferences("agentroom", Context.MODE_PRIVATE)

    var baseUrl: String
        get() = sp.getString(KEY_URL, "").orEmpty()
        set(value) = sp.edit().putString(KEY_URL, normalize(value)).apply()

    var token: String
        get() = sp.getString(KEY_TOKEN, "").orEmpty()
        set(value) = sp.edit().putString(KEY_TOKEN, value.trim()).apply()

    val configured: Boolean get() = baseUrl.isNotBlank()

    /** 当前配置的 host，用来判断哪些链接留在 App 里、哪些交给浏览器 */
    val host: String
        get() = runCatching { Uri.parse(baseUrl).host.orEmpty() }.getOrDefault("")

    /** 聊天页地址。口令走查询参数，页面自己会存进 localStorage。 */
    fun pageUrl(): String {
        if (token.isBlank()) return baseUrl
        val sep = if (baseUrl.contains("?")) "&" else "?"
        return baseUrl + sep + "token=" + Uri.encode(token)
    }

    fun save(url: String, token: String) {
        this.baseUrl = url
        this.token = token
    }

    companion object {
        private const val KEY_URL = "base_url"
        private const val KEY_TOKEN = "token"

        /** 补协议、去尾部斜杠，让「192.168.1.5:8090」这种也能直接用 */
        fun normalize(raw: String): String {
            var s = raw.trim()
            if (s.isEmpty()) return ""
            if (!s.startsWith("http://") && !s.startsWith("https://")) s = "http://$s"
            while (s.endsWith("/")) s = s.dropLast(1)
            return s
        }
    }
}
