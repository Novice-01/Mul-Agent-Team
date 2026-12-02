package com.agentroom.app

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import com.agentroom.app.ts.tsnetbridge.Bridge
import com.agentroom.app.ts.tsnetbridge.Tsnetbridge
import org.json.JSONObject
import java.io.File

/**
 * 应用内 Tailscale：不用装官方 App，也不用系统 VPN。
 *
 * Go 侧的 tsnet 节点跑在 App 进程里，并开一个只监听 127.0.0.1 的 HTTP 代理。
 * Kotlin 这边负责三件事：发起登录（拿到 URL 交给浏览器）、轮询状态、
 * 把本地代理端口交给 RoomClient。
 */
class EmbeddedTailscale(private val ctx: Context) {

    data class Status(
        val state: String,
        val authUrl: String,
        val ready: Boolean,
        val proxyPort: Int,
        val ips: List<String>,
        val dnsName: String,
        val loginName: String,
        val error: String,
    )

    data class Peer(
        val ok: Boolean,
        val host: String,
        val loginName: String,
        val dnsName: String,
        val error: String,
    )

    /** tailnet 里的一台设备。自动发现服务端用。 */
    data class TailnetPeer(
        val loginName: String,
        val dnsName: String,
        val ips: List<String>,
        val online: Boolean,
    )

    /**
     * 设备列表的结果。三种情况必须分开，不然界面上全变成「桥接库不支持」：
     *  - supported=false：AAR 里没有 PeersJSON（旧包），只能手动填地址
     *  - ok=false：有接口但读不到，error 里是 Go 侧给的原因（没启动 / 没登录 / 超时）
     *  - ok=true：拿到了列表，空列表意味着 tailnet 里真的只有自己
     */
    data class PeersResult(
        val supported: Boolean,
        val ok: Boolean,
        val error: String,
        val peers: List<TailnetPeer>,
    )

    /**
     * 列出 tailnet 里的设备。Go 侧新加的 PeersJSON() 靠反射调用：
     * 本机没 Go，本地 APK 可能用的是旧 AAR，直接写代码会编译不过。
     * 方法在 Bridge 这个 final class 上（gomobile 生成的 native 方法），
     * 所以从 Bridge::class.java 找，别从实例的 javaClass 找。
     */
    fun peersResult(): PeersResult {
        val m = try {
            Bridge::class.java.methods.firstOrNull {
                // gomobile 把导出方法转成小驼峰：StatusJSON -> statusJSON
                it.name.equals("peersJSON", ignoreCase = true)
            }
        } catch (e: Exception) {
            null
        } ?: return PeersResult(false, false, "", emptyList())

        return try {
            val o = JSONObject(m.invoke(bridge) as String)
            val out = ArrayList<TailnetPeer>()
            o.optJSONArray("peers")?.let { arr ->
                for (i in 0 until arr.length()) {
                    val p = arr.optJSONObject(i) ?: continue
                    val ips = ArrayList<String>()
                    p.optJSONArray("ips")?.let { ja ->
                        for (j in 0 until ja.length()) ips.add(ja.optString(j))
                    }
                    out.add(TailnetPeer(
                        loginName = p.optString("login_name", ""),
                        dnsName = p.optString("dns_name", ""),
                        ips = ips,
                        online = p.optBoolean("online", false),
                    ))
                }
            }
            PeersResult(true, o.optBoolean("ok", false), o.optString("error", ""), out)
        } catch (e: Exception) {
            PeersResult(true, false, e.message ?: e.javaClass.simpleName, emptyList())
        }
    }

    fun peers(): List<TailnetPeer> = peersResult().peers

    private val bridge: Bridge = Tsnetbridge.new_(
        File(ctx.filesDir, "tsnet").absolutePath,
        "",              // 空 = 官方控制服务器
        "agentroom-phone",
    )
    private val ui = Handler(Looper.getMainLooper())
    private var running = false
    private var authOpened = false
    private var onUpdate: ((Status) -> Unit)? = null

    val proxyPort: Int get() = bridge.proxyPort().toInt()

    fun status(): Status = try {
        val o = JSONObject(bridge.statusJSON())
        val arr = o.optJSONArray("ips")
        val ips = ArrayList<String>()
        if (arr != null) for (i in 0 until arr.length()) ips.add(arr.optString(i))
        Status(
            state = o.optString("state", ""),
            authUrl = o.optString("auth_url", ""),
            ready = o.optBoolean("ready", false),
            proxyPort = o.optInt("proxy_port", 0),
            ips = ips,
            dnsName = o.optString("dns_name", ""),
            loginName = o.optString("login_name", ""),
            error = o.optString("error", ""),
        )
    } catch (e: Exception) {
        Status("error", "", false, 0, emptyList(), "", "", e.message.orEmpty())
    }

    /** 查目标主机在 tailnet 里的登录邮箱 —— 连之前用它确认是不是自己的服务端 */
    fun peerIdentity(host: String): Peer = try {
        val o = JSONObject(bridge.peerIdentity(host))
        Peer(
            ok = o.optBoolean("ok", false),
            host = o.optString("host", host),
            loginName = o.optString("login_name", ""),
            dnsName = o.optString("dns_name", ""),
            error = o.optString("error", ""),
        )
    } catch (e: Exception) {
        Peer(false, host, "", "", e.message.orEmpty())
    }

    /** 启动节点并开始轮询。登录状态在 filesDir/tsnet 里，重启不用重新认证。 */
    fun start(onUpdate: (Status) -> Unit) {
        this.onUpdate = onUpdate
        if (running) return
        running = true
        try {
            bridge.start()
        } catch (e: Exception) {
            onUpdate(status().copy(error = e.message.orEmpty(), state = "error"))
            return
        }
        ui.post(poll)
    }

    private val poll = object : Runnable {
        override fun run() {
            if (!running) return
            val s = status()
            // 认证 URL 只在 NeedsLogin 阶段出现。只弹一次，别反复打断用户。
            if (s.authUrl.isNotBlank() && !authOpened &&
                (s.state == "NeedsLogin" || s.state == "Starting")
            ) {
                authOpened = true
                runCatching {
                    ctx.startActivity(
                        Intent(Intent.ACTION_VIEW, Uri.parse(s.authUrl))
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    )
                }
            }
            onUpdate?.invoke(s)
            ui.postDelayed(this, 1000)
        }
    }

    /** 设置页的「登录 / 重新登录」按钮 */
    fun login() {
        authOpened = false
        runCatching { bridge.startLogin() }
        if (!running) start { }
    }

    fun logout() {
        authOpened = false
        runCatching { bridge.logout() }
    }

    fun stop() {
        running = false
        ui.removeCallbacksAndMessages(null)
        runCatching { bridge.close() }
    }
}
