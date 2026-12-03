package com.agentroom.app.net

import android.graphics.BitmapFactory
import android.os.Handler
import android.os.Looper
import android.util.Log
import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ConnectionPool
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Proxy
import java.util.concurrent.TimeUnit

interface RoomListener {
    fun onBootstrap(messages: List<Msg>, agents: List<Agent>)
    fun onMessage(m: Msg)
    fun onChunk(id: Long, text: String)
    fun onFinal(id: Long, text: String, fmt: String, steps: List<Step>)
    /** 任务结束（干完 / 失败 / 被判超时）。App 不在前台时用它发通知。 */
    fun onTaskEnd(agent: String, status: String, text: String, task: String)
    fun onAgents(agents: List<Agent>)
    /** 连接状态文案：已连接 / 连接断开，正在重连… */
    fun onStatus(text: String, connected: Boolean)
    /** 拉初始状态失败（WS 也没通的时候才提示） */
    fun onError(text: String)
}

/**
 * 和服务端说话的全部逻辑：一个 HTTP 客户端 + 一条 WebSocket。
 *
 * 协议跟网页版完全一致，服务端不用改：
 *   GET  /api/state       拉历史 + 成员（x-token 头）
 *   POST /api/send        发一句话（x-token 头）
 *   WS   /ws?token=…      收推送：bootstrap / message / chunk / final / agents
 *
 * WebSocket 只在服务端往客户端推，客户端不往上写——发消息走 HTTP。
 */
class RoomClient(baseUrl: String, token: String,
                 proxyHost: String? = null, proxyPort: Int = 0,
                 deviceToken: String = "") {

    private fun buildClient(host: String?, port: Int): OkHttpClient =
        OkHttpClient.Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.MILLISECONDS)  // WS 是长连接，不能超时
            .pingInterval(20, TimeUnit.SECONDS)    // 协议级心跳，和 uvicorn 的默认值对齐
            .apply {
                // 应用内 tsnet 模式：HTTP 和 WebSocket 都走这个本地代理
                if (!host.isNullOrBlank() && port > 0) {
                    proxy(Proxy(Proxy.Type.HTTP, InetSocketAddress(host, port)))
                }
                // 配对码已下线，这个令牌留着只为兼容旧装机；服务端现在不看它
                addInterceptor { chain ->
                    val req = if (this@RoomClient.deviceToken.isBlank()) chain.request() else
                        chain.request().newBuilder()
                            .header("x-device-token", this@RoomClient.deviceToken)
                            .build()
                    chain.proceed(req)
                }
            }
            .build()

    /**
     * 发请求专用客户端，和 WS 那份分开。
     *
     * 为什么必须分开：WS 是长连接，`readTimeout` 只能设 0（否则空闲就断），
     * 共用同一个客户端的话，HTTP 请求也跟着变成「永远不超时」；配合连接池复用，
     * 隧道闪断之后池里那条老 socket 就成了僵尸——写得进去、读不回来，界面表现
     * 就是「发了没反应」，等 20 秒才报 timeout。
     * 这里把池设成不用（keepAlive 1 秒、容量 0），每条请求都新拨一次，
     * 拨不通就立刻失败，交给上层重连 / 重启隧道。
     */
    private fun buildApi(host: String?, port: Int): OkHttpClient =
        OkHttpClient.Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(20, TimeUnit.SECONDS)
            .writeTimeout(20, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .connectionPool(ConnectionPool(0, 1, TimeUnit.SECONDS))
            .apply { if (!host.isNullOrBlank() && port > 0) proxy(proxyFor(host, port)) }
            .build()

    /** 应用内 tsnet 模式：请求要经过 127.0.0.1:<proxyPort> 这个本地代理。 */
    private fun proxyFor(host: String, port: Int): Proxy =
        Proxy(Proxy.Type.HTTP, InetSocketAddress(host, port))

    private var http = buildClient(proxyHost, proxyPort)
    private var api = buildApi(proxyHost, proxyPort)

    private val main = Handler(Looper.getMainLooper())
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    private var base = baseUrl.trimEnd('/')
    private var token = token
    private var deviceToken = deviceToken
    private var ws: WebSocket? = null
    private var retry = 0
    private var stopped = false

    /**
     * 隧道看起来还连着、其实已经不通时，交给界面决定要不要重启内嵌 tsnet。
     * 12-03 22:50 那次就是这样：手机本地 socket 全 ESTABLISHED，界面显示「已连接」，
     * 但 Mac 侧节点早就 offline，发出去的话全积在系统发送缓冲里（每条卡 514 字节）。
     */
    var tunnelRestart: (() -> Unit)? = null

    private var healthFails = 0
    private var lastRestartAt = 0L

    private val healthTick = object : Runnable {
        override fun run() {
            if (stopped || ws == null) return
            probeHealth()
            main.postDelayed(this, 15_000)
        }
    }

    var listener: RoomListener? = null

    val connected: Boolean get() = ws != null

    fun reconfigure(baseUrl: String, token: String, proxyHost: String? = null,
                    proxyPort: Int = 0, deviceToken: String = "") {
        val proxyChanged = proxyHost != lastProxyHost || proxyPort != lastProxyPort ||
            deviceToken != this.deviceToken
        this.base = baseUrl.trimEnd('/')
        this.token = token
        this.deviceToken = deviceToken
        if (proxyChanged) {
            lastProxyHost = proxyHost
            lastProxyPort = proxyPort
            http = buildClient(proxyHost, proxyPort)
            api = buildApi(proxyHost, proxyPort)
        }
    }

    private var lastProxyHost: String? = proxyHost
    private var lastProxyPort: Int = proxyPort

    // ------------------------------------------------------------ 连接
    fun start() {
        stopped = false
        if (ws != null) return          // onStart 可能被叫好几次，别叠加 socket
        openWs()
    }

    fun stop() {
        stopped = true
        main.removeCallbacks(healthTick)
        ws?.close(1000, "bye")
        ws = null
        main.removeCallbacksAndMessages(null)
    }

    private fun wsUrl(): String {
        val proto = if (base.startsWith("https")) "wss" else "ws"
        val host = base.removePrefix("https://").removePrefix("http://")
        // 没有口令就别发一个空 ?token= 过去迷惑日志；
        // 有口令一定要带：服务端可能是 token/both 模式，只认 tailnet 身份的
        // tailscale 模式会忽略它。
        if (token.isEmpty()) return "$proto://$host/ws"
        return "$proto://$host/ws?token=${java.net.URLEncoder.encode(token, "UTF-8")}"
    }

    private fun openWs() {
        if (stopped) return
        val req = Request.Builder().url(wsUrl()).apply {
            if (deviceToken.isNotBlank()) header("x-device-token", deviceToken)
        }.build()
        ws = http.newWebSocket(req, object : WebSocketListener() {

            override fun onOpen(webSocket: WebSocket, response: Response) {
                retry = 0
                healthFails = 0
                post { listener?.onStatus("已连接", true) }
                // 隧道断过一次之后，池里可能还躺着「写不进也读不回」的老连接。
                // 每次 WS 重新落地都清一遍，别让下一发消息撞上去。
                runCatching { api.connectionPool.evictAll() }
                // WS 握手成功不等于链路通：tsnet 假死时 TCP 还是 ESTABLISHED，
                // 只有真的发一个请求过去才知道对面还在不在。
                main.removeCallbacks(healthTick)
                main.postDelayed(healthTick, 15_000)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handle(text)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w("RoomClient", "ws failure: ${t.message}")
                main.removeCallbacks(healthTick)
                ws = null
                if (response?.code == 401) {
                    stopped = true
                    post { listener?.onError("口令不对，检查访问口令") }
                    return
                }
                scheduleReconnect()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                main.removeCallbacks(healthTick)
                ws = null
                // 服务端在握手阶段直接 close：4401 口令不对，4403 来源不是本机。
                // 这两种重连一万次也没用，说清楚原因就停手。
                val why = when (code) {
                    4401 -> "口令不对，检查访问口令"
                    4403 -> "服务端拒绝：身份未通过（tailnet 账号不对，或服务端开了白名单）"
                    else -> null
                }
                if (why != null) {
                    stopped = true
                    post { listener?.onError(why) }
                    return
                }
                if (!stopped) scheduleReconnect()
            }
        })
    }

    /** 走同一条隧道打一发 /api/health，连续两次不过就当链路死了。 */
    private fun probeHealth() {
        val req = Request.Builder().url("$base/api/health")
            .header("x-token", token)
            .build()
        val call = api.newCall(req)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                markDead("请求没过：${e.message}")
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    when {
                        it.isSuccessful -> healthFails = 0
                        // 口令 / 身份不对跟隧道没关系，重启一百次也没用。
                        it.code == 401 || it.code == 403 -> {
                            healthFails = 0
                            post { listener?.onError("服务端拒绝：口令或 tailnet 身份不对") }
                        }
                        else -> markDead("返回 ${it.code}")
                    }
                }
            }
        })
    }

    private fun markDead(reason: String) {
        if (stopped) return
        healthFails += 1
        Log.w("RoomClient", "链路检查失败（第 $healthFails 次）：$reason")
        if (healthFails < 2) return
        healthFails = 0
        main.removeCallbacks(healthTick)
        // 本地 socket 还好着，但对面的包已经没人收了。必须主动断掉重连，
        // 并把隧道交给界面重启一次；否则用户看到的是「已连接」，发出去的话
        // 一条都不到，聊天框也永远不更新。
        runCatching { ws?.cancel() }
        ws = null
        post { listener?.onStatus("隧道没响应，正在恢复…", false) }
        // 两分钟内最多重启一次隧道，免得「连不上 → 重启 → 连不上」自己转圈。
        val now = System.currentTimeMillis()
        if (tunnelRestart != null && now - lastRestartAt > 120_000) {
            lastRestartAt = now
            runCatching { tunnelRestart?.invoke() }
        }
        scheduleReconnect()
    }

    private fun scheduleReconnect() {
        if (stopped) return
        retry = (retry + 1).coerceAtMost(8)
        val delay = (400L * retry).coerceAtMost(5000L)
        post { listener?.onStatus("连接断开，正在重连…", false) }
        main.postDelayed({ openWs() }, delay)
    }

    // ------------------------------------------------------------ 收帧
    private fun handle(text: String) {
        val o = try {
            JSONObject(text)
        } catch (e: Exception) {
            return
        }
        when (o.optString("type")) {
            "bootstrap" -> {
                val msgs = Json.msgs(o.optJSONArray("messages"))
                val agents = Json.agents(o.optJSONArray("agents"))
                post { listener?.onBootstrap(msgs, agents) }
            }
            "message" -> {
                val m = o.optJSONObject("data") ?: return
                val msg = Json.msg(m)
                post { listener?.onMessage(msg) }
            }
            "chunk" -> {
                val id = o.optLong("id")
                val t = o.optString("text")
                post { listener?.onChunk(id, t) }
            }
            "final" -> {
                val id = o.optLong("id")
                val t = o.optString("text")
                val fmt = o.optString("fmt", "plain").ifEmpty { "plain" }
                // final 帧带的是数组，要走 stepList；steps() 收的是 meta（对象或字符串），
                // 传数组进去只会得到空列表——之前「执行过程」在安卓端一直是空的就为这个。
                val steps = Json.stepList(o.optJSONArray("steps"))
                post { listener?.onFinal(id, t, fmt, steps) }
            }
            "task_end" -> {
                // 单独一帧，不和 final 混：协作式任务根本没有流式气泡，
                // 只有这一帧能告诉手机「结束了，该提醒人」。
                val agent = o.optString("agent")
                val status = o.optString("status", "done").ifEmpty { "done" }
                val bodyText = o.optString("text")
                val task = o.optString("task")
                post { listener?.onTaskEnd(agent, status, bodyText, task) }
            }
            "agents" -> {
                val agents = Json.agents(o.optJSONArray("data"))
                post { listener?.onAgents(agents) }
            }
        }
    }

    // ------------------------------------------------------------ 发
    fun fetchState() {
        val req = Request.Builder()
            .url("$base/api/state")
            .header("x-token", token)
            .build()
        api.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { listener?.onError("连不上服务端：${e.message}") }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val body = it.body?.string().orEmpty()
                    if (!it.isSuccessful) {
                        post { listener?.onError("服务端返回 ${it.code}") }
                        return
                    }
                    try {
                        val o = JSONObject(body)
                        val msgs = Json.msgs(o.optJSONArray("messages"))
                        val agents = Json.agents(o.optJSONArray("agents"))
                        post { listener?.onBootstrap(msgs, agents) }
                    } catch (e: Exception) {
                        post { listener?.onError("返回内容解析失败") }
                    }
                }
            }
        })
    }

    /** 翻更早的历史。beforeId 是当前最早那条的 id，不是页码——新消息进来不会顶乱游标。 */
    fun fetchEarlier(beforeId: Long, onDone: (List<Msg>, Boolean) -> Unit,
                     onFail: (String) -> Unit) {
        if (beforeId <= 0) return
        val req = Request.Builder()
            .url("$base/api/messages?before=$beforeId&limit=60")
            .header("x-token", token)
            .build()
        api.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { onFail(e.message ?: "网络错误") }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val body = it.body?.string().orEmpty()
                    if (!it.isSuccessful) {
                        post { onFail(if (it.code == 401) "口令不对" else "服务端返回 ${it.code}") }
                        return
                    }
                    try {
                        val o = JSONObject(body)
                        val msgs = Json.msgs(o.optJSONArray("messages"))
                        val more = o.optBoolean("has_more", false)
                        post { onDone(msgs, more) }
                    } catch (e: Exception) {
                        post { onFail("返回内容解析失败") }
                    }
                }
            }
        })
    }

    /** 取缩略图。服务端按 id 缓存；这里只负责异步解码，不占主线程。 */
    fun loadThumb(id: String, onBitmap: (android.graphics.Bitmap) -> Unit) {
        val enc = { s: String -> java.net.URLEncoder.encode(s, "UTF-8") }
        var url = "$base/api/artifacts/${enc(id)}/thumb?token=${enc(token)}"
        if (deviceToken.isNotBlank()) url += "&device_token=${enc(deviceToken)}"
        val req = Request.Builder().url(url).build()
        api.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) = Unit
            override fun onResponse(call: Call, response: Response) {
                response.use {
                    if (!it.isSuccessful) return
                    val bytes = it.body?.bytes() ?: return
                    val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return
                    onBitmap(bmp)
                }
            }
        })
    }

    fun send(content: String, onFail: (String) -> Unit) {
        val body = JSONObject().put("content", content).toString()
        val req = Request.Builder()
            .url("$base/api/send")
            .header("x-token", token)
            .post(body.toRequestBody(jsonType))
            .build()
        val call = api.newCall(req)
        // 不带超时的话，隧道半死时这个请求会一直挂着：输入框已经清了、气泡也没出来，
        // 用户以为「点了没反应」。20 秒内没结果就当失败，把话还给输入框。
        call.timeout().timeout(20, TimeUnit.SECONDS)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { onFail(e.message ?: "网络错误") }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    if (!it.isSuccessful) {
                        val code = it.code
                        post { onFail(if (code == 401) "口令不对" else "服务端返回 $code") }
                    }
                }
            }
        })
    }

    private fun post(block: () -> Unit) {
        main.post(block)
    }
}
