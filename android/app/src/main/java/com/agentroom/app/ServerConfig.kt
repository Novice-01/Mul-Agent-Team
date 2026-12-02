package com.agentroom.app

import android.content.Context

/**
 * 服务器地址和口令，存在 SharedPreferences 里。
 *
 * 只存这两样东西——聊天记录、任务都在服务端的 SQLite 里，
 * App 自己不落任何业务数据，卸载重装只要重新填地址和口令。
 * 口令也不拼到 URL 上：原生客户端直接走 x-token 头，不进网址栏、不进日志。
 */
class ServerConfig(context: Context) {

    private val sp = context.getSharedPreferences("agentroom", Context.MODE_PRIVATE)
    private val secure = SecureStore(context)

    var baseUrl: String
        get() = sp.getString(KEY_URL, "").orEmpty()
        set(value) = sp.edit().putString(KEY_URL, normalize(value)).apply()

    var token: String
        get() = sp.getString(KEY_TOKEN, "").orEmpty()
        set(value) = sp.edit().putString(KEY_TOKEN, value.trim()).apply()

    /** 用 tailnet 身份代替口令：服务端 auth.mode=tailscale/both 时勾上 */
    var useTailscale: Boolean
        get() = sp.getBoolean(KEY_TS, false)
        set(value) = sp.edit().putBoolean(KEY_TS, value).apply()

    /** 把 Tailscale 客户端嵌进 App：不装官方 App，App 内弹浏览器认证 */
    var useEmbeddedTs: Boolean
        get() = sp.getBoolean(KEY_EMBEDDED_TS, false)
        set(value) = sp.edit().putBoolean(KEY_EMBEDDED_TS, value).apply()

    /** 允许连接的服务端 tailnet 邮箱。连之前先核对对端身份，不匹配就拒绝连接 */
    var expectedServerEmail: String
        get() = sp.getString(KEY_SERVER_EMAIL, "").orEmpty()
        set(value) = sp.edit().putString(KEY_SERVER_EMAIL, value.trim().lowercase()).apply()

    /** 配对拿到的设备令牌，存 Keystore 加密后的偏好里 */
    var deviceToken: String
        get() = secure.get(KEY_DEVICE_TOKEN).orEmpty()
        set(value) {
            if (value.isBlank()) secure.remove(KEY_DEVICE_TOKEN) else secure.put(KEY_DEVICE_TOKEN, value.trim())
        }

    /** 后台保持连接：前台服务挂着 WS，任务跑完才能弹通知。
    关掉之后 App 一退到后台就断开，省电，但也收不到提醒。 */
    var keepAlive: Boolean
        get() = sp.getBoolean(KEY_KEEP_ALIVE, true)
        set(value) = sp.edit().putBoolean(KEY_KEEP_ALIVE, value).apply()

    /**
     * 真正发给服务端的口令。
     *
     * 以前在 Tailscale / 内嵌 TS 模式下直接把它清空，理由是「用 tailnet 身份，
     * 不该再带口令」。可服务端默认是 token 模式，于是「内嵌 TS + token 服务端」
     * 这个组合必然 401，而界面上只会显示连接失败，看不出是缺了口令。
     * 现在有就发：服务端是 tailscale 模式会忽略这个头，是 token 模式正好需要。
     */
    val effectiveToken: String get() = token

    val configured: Boolean get() = baseUrl.isNotBlank()

    fun save(url: String, token: String, useTailscale: Boolean = false,
             useEmbeddedTs: Boolean = false) {
        this.baseUrl = url
        this.token = token
        this.useTailscale = useTailscale
        this.useEmbeddedTs = useEmbeddedTs
    }

    companion object {
        private const val KEY_URL = "base_url"
        private const val KEY_TOKEN = "token"
        private const val KEY_TS = "use_tailscale"
        private const val KEY_EMBEDDED_TS = "use_embedded_ts"
        private const val KEY_SERVER_EMAIL = "server_tailnet_email"
        private const val KEY_DEVICE_TOKEN = "device_token"
        private const val KEY_KEEP_ALIVE = "keep_alive"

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
