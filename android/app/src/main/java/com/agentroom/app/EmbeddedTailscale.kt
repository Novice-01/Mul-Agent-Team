package com.agentroom.app

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.util.Log
import com.agentroom.app.ts.tsnetbridge.Bridge
import com.agentroom.app.ts.tsnetbridge.Tsnetbridge
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors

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
        /** 节点密钥过期：后端仍是 Running，但所有连接会被拒，得重新登录。 */
        val expired: Boolean,
        /**
         * 最近一次拨号到控制平面失败的原因。卡在「等待认证」时把它显示出来，
         * 用户才知道是网络断了，而不是自己没点授权。
         */
        val dialError: String,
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

    /** Go 侧日志（tsnet 的每一步 + panic 栈）。进程被 panic 杀掉后它还在。 */
    private val logFile: File get() = File(ctx.filesDir, "tsnet/bridge.log")

    /**
     * 启动前落的标记，正常返回就删掉。
     *
     * Go 的 panic 如果发生在 tsnet 自己起的 goroutine 里，recover 兜不住，
     * 进程会当场被 abort——下一次启动看到这个标记还在，就知道上一轮是
     * 「启动时崩过一次」，别再自动重试把用户刚打开的界面弄没了。
     */
    private val startMarker: File get() = File(ctx.filesDir, "tsnet/start.pending")

    /** 上一个进程是不是死在启动里。 */
    val crashedLastRun: Boolean get() = startMarker.exists()

    /** 最近一段 Go 日志，设置页拿来当诊断信息显示。 */
    fun logTail(max: Int = 3000): String = runCatching {
        val f = logFile
        if (!f.exists()) "" else {
            val t = f.readText()
            if (t.length <= max) t else t.takeLast(max)
        }
    }.getOrDefault("")

    private val ui = Handler(Looper.getMainLooper())
    // 启动/登录都放这条线程：bridge.start() 是同步 Go 调用，会做网络和磁盘初始化
    private val worker = Executors.newSingleThreadExecutor()
    @Volatile private var running = false
    @Volatile private var starting = false
    @Volatile private var pendingLogin = false
    @Volatile private var lastError = ""
    private var authOpened = false
    private var onUpdate: ((Status) -> Unit)? = null

    val proxyPort: Int get() = bridge.proxyPort().toInt()

    fun status(): Status = try {
        val o = JSONObject(bridge.statusJSON())
        val arr = o.optJSONArray("ips")
        val ips = ArrayList<String>()
        if (arr != null) for (i in 0 until arr.length()) ips.add(arr.optString(i))
        var st = Status(
            state = o.optString("state", ""),
            authUrl = o.optString("auth_url", ""),
            ready = o.optBoolean("ready", false),
            proxyPort = o.optInt("proxy_port", 0),
            ips = ips,
            dnsName = o.optString("dns_name", ""),
            loginName = o.optString("login_name", ""),
            error = o.optString("error", ""),
            expired = o.optBoolean("expired", false),
            dialError = o.optString("dial_error", ""),
        )
        // Go 侧只知道「server 是 nil」，不知道 Kotlin 这边启动时抛了什么。
        // 把启动失败的原因补进去，界面才不是干巴巴一句 not-started。
        if (st.state == "not-started" && lastError.isNotBlank()) {
            st = st.copy(state = "error", error = lastError)
        }
        st
    } catch (e: Exception) {
        Status(
            state = "error",
            authUrl = "",
            ready = false,
            proxyPort = 0,
            ips = emptyList(),
            dnsName = "",
            loginName = "",
            error = e.message.orEmpty(),
            expired = false,
            dialError = "",
        )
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
    fun start(manual: Boolean = false, onUpdate: ((Status) -> Unit)? = null) {
        if (onUpdate != null) this.onUpdate = onUpdate
        if (running || starting) return
        if (!manual && startMarker.exists()) {
            // 上一轮是这个标记没删掉就没了：Go 的 panic 把进程 abort 了。
            // 再自动启动只会再崩一次，界面连进都进不去；先停在错误态，
            // 把原因留给设置页的「诊断信息」，用户点「登录」再手动重试。
            lastError = "上次启动时 Tailscale 崩溃，已跳过自动启动。设置里的诊断信息可以看到原因。"
            ui.post { this.onUpdate?.invoke(status().copy(state = "error", error = lastError)) }
            return
        }
        starting = true
        // 先推一次当前状态，别让界面停在 null 上
        ui.post { this.onUpdate?.invoke(status()) }
        // bridge.start() 是 Go 的同步调用，会做网络和文件初始化，可能阻塞几秒。
        // 放在主线程会 ANR，更糟的是失败后没人知道为什么。
        worker.execute {
            startMarker.parentFile?.mkdirs()
            runCatching { startMarker.writeText(System.currentTimeMillis().toString()) }
            val err = try {
                bridge.start()
                ""
            } catch (e: Throwable) {
                // 连 UnsatisfiedLinkError 一起抓：ABI 不匹配时是 Error 不是 Exception
                Log.w(TAG, "tsnet start 抛异常", e)
                e.message ?: e.javaClass.simpleName
            }
            if (err.isNotEmpty()) {
                runCatching { startMarker.delete() }
            } else {
                // Start 返回不代表稳了：tsnet 内部起的 goroutine 常常在返回之后
                // 才 panic，那会儿进程直接没了。留 5 秒再删标记，用独立线程是
                // 为了不把 worker 占住（登录等操作还排在它后面）。
                Thread {
                    runCatching { Thread.sleep(5000) }
                    runCatching { startMarker.delete() }
                }.start()
            }
            ui.post {
                starting = false
                if (err.isNotEmpty()) {
                    // 关键：失败必须复位 running，否则以后每次 start() 都早退，
                    // 节点永远停在 not-started，点登录也没反应。
                    running = false
                    lastError = err
                    Log.w(TAG, "tsnet start failed: $err")
                    this.onUpdate?.invoke(status().copy(state = "error", error = err))
                    return@post
                }
                running = true
                lastError = ""
                ui.removeCallbacks(poll)
                ui.post(poll)
                if (pendingLogin) doStartLogin()
            }
        }
    }

    // 看门狗：tsnet 自己会「假装还在跑」。控制平面断开、切网卡、DERP 换路之后，
    // 本地状态照样报 Running，可 tailnet 里的其他设备已经看不到这台手机了
    // （2026-12-03 就是这样：手机界面还在转「正在重连」，Mac 那边显示节点 offline）。
    // 连续两分钟没就绪就自己重启一次，最多三次，间隔不短于五分钟。
    private var lastReadyAt = 0L
    private var lastRestartAt = 0L
    private var restarts = 0

    private val poll = object : Runnable {
        override fun run() {
            if (!running) return
            val s = status()
            // tsnet 在 NeedsLogin 时会自己发起登录并把 URL 写进 Status。
            // 只要还没 ready 且拿到了 URL 就打开浏览器，别限定在某个 state 上——
            // 状态可能从 Starting 直接跳到 NeedsLogin，也可能停在 Stopped。
            if (s.authUrl.isNotBlank() && !authOpened && !s.ready) {
                authOpened = true
                val ok = runCatching {
                    ctx.startActivity(
                        Intent(Intent.ACTION_VIEW, Uri.parse(s.authUrl))
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    )
                }.isSuccess
                if (!ok) Log.w(TAG, "打不开认证页：${s.authUrl}")
            }
            onUpdate?.invoke(s)
            watchdog(s)
            ui.postDelayed(this, 1000)
        }
    }

    /** 设置页的「登录 / 重新登录」按钮。节点没起来就先起节点，起来了再要认证 URL。 */
    fun login() {
        authOpened = false
        pendingLogin = true
        if (running) {
            doStartLogin()
        } else {
            // start() 成功后会自动接上 doStartLogin()。
            // manual=true：用户明确点了「登录」，就算上一轮崩过也让他再试一次。
            start(manual = true)
        }
    }

    private fun doStartLogin() {
        pendingLogin = false
        worker.execute {
            val err = try {
                bridge.startLogin()
                ""
            } catch (e: Throwable) {
                Log.w(TAG, "startLogin 抛异常", e)
                e.message ?: e.javaClass.simpleName
            }
            ui.post {
                if (err.isNotEmpty()) {
                    lastError = err
                    Log.w(TAG, "startLogin failed: $err")
                    onUpdate?.invoke(status().copy(state = "error", error = err))
                }
            }
        }
    }

    private fun watchdog(s: Status) {
        val now = System.currentTimeMillis()
        if (s.ready) {
            lastReadyAt = now
            restarts = 0
            return
        }
        // 等待认证时重启没用，只会把用户刚打开的那次授权流程打断。
        if (s.authUrl.isNotBlank() || s.expired) return
        if (lastReadyAt == 0L) return
        if (now - lastReadyAt < 120_000) return
        if (restarts >= 3 || now - lastRestartAt < 300_000) return
        restarts += 1
        lastRestartAt = now
        Log.w(TAG, "tsnet 连续 ${(now - lastReadyAt) / 1000}s 没就绪，重启第 $restarts 次")
        restart("长时间未就绪")
    }

    /** 关掉再起一次。用于「本地看着在跑、外面已经看不见这台机器」的情况。 */
    fun restart(reason: String = "") {
        val now = System.currentTimeMillis()
        // 两个地方会叫它：链路判死（RoomClient）和看门狗。15 秒内只做一次，
        // 免得多线程同时 close/start 把 Go 侧的状态搅乱。
        if (now - lastHardRestartAt < 15_000) return
        lastHardRestartAt = now
        Log.w(TAG, "重启 tsnet：$reason")
        // 之前启动失败过（running=false）也必须能重启：否则隧道一崩，
        // 后面所有 restart 都早退，只能等用户重新打开 App。
        val wasAlive = running || starting
        running = false
        starting = false
        authOpened = false
        lastReadyAt = 0L
        ui.removeCallbacks(poll)
        // bridge.close() 是 Go 的同步调用，可能阻塞几百毫秒，不能在主线程上做。
        // 丢进 worker（单线程）能保证 close 一定排在后面的 start 前面。
        worker.execute {
            if (wasAlive) runCatching { bridge.close() }
            ui.post { start(manual = true) }
        }
    }

    private var lastHardRestartAt = 0L

    fun logout() {
        authOpened = false
        runCatching { bridge.logout() }
    }

    fun stop() {
        running = false
        starting = false
        pendingLogin = false
        ui.removeCallbacksAndMessages(null)
        runCatching { bridge.close() }
    }

    private companion object {
        const val TAG = "AgentRoom/tsnet"
    }
}
