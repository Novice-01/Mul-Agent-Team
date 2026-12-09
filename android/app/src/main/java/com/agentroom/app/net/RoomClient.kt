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
    /** 本轮「探活连续失败」是从什么时候开始的，0 = 现在链路是好的。 */
    private var deadSince = 0L
    /** 判死前给多久的宽限：网络刚切换时多给点时间让 tsnet 自己换路。 */
    private var deadGraceMs = 30_000L

    /**
     * 链路看门狗。跟 WS 活不活着完全无关——这正是 2.6.18 没救回来的原因：
     * 隧道一断，WS 先 onFailure（ws=null），原来的实现 `if (ws == null) return`
     * 直接把自己停了，于是「探活失败 → 重启隧道」这条唯一的自救路径也停了，
     * App 只剩下无限重连，界面写着「连接断开，正在重连…」，用户怎么等都不会好。
     */
    private val healthTick = object : Runnable {
        override fun run() {
            if (stopped) return
            probeHealth()
            main.postDelayed(this, HEALTH_TICK_MS)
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
        deadSince = 0L
        healthFails = 0
        // 看门狗从 start 就开始跑，不等 WS 握手：WS 连不上的时候更需要它。
        main.removeCallbacks(healthTick)
        main.postDelayed(healthTick, HEALTH_TICK_MS)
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

    /**
     * 系统默认网络换了（Wi-Fi ⇄ 蜂窝、换热点、地铁里断一下又回来）。
     *
     * 内嵌 tsnet 的 socket 是 Go 侧绑在旧网卡上建的：换网之后本地状态照旧
     * Running，包却一条都发不出去，Mac 那边看到的就是「这台手机 offline」。
     * 换网时把宽限期收紧到 8 秒——真断了就赶紧重启，别让用户干等 30 秒。
     */
    fun onNetworkChanged() {
        if (stopped) return
        Log.w("RoomClient", "默认网络变了，收紧链路宽限并立刻探一次")
        deadGraceMs = 8_000L
        deadSince = 0L
        healthFails = 0
        main.removeCallbacks(healthTick)
        main.postDelayed(healthTick, 1_000)
    }

    /**
     * 手动「现在重连一次」：扔掉现有 socket（连通池里的僵尸），从零握手。
     * 设置页的「重启隧道」按钮用；同时把节流计数清零，让下一次判死能立刻动手。
     */
    fun reconnectNow() {
        if (stopped) { start(); return }
        retry = 0
        lastRestartAt = 0L
        healthFails = 0
        deadSince = 0L
        runCatching { ws?.cancel() }
        ws = null
        runCatching { http.connectionPool.evictAll() }
        runCatching { api.connectionPool.evictAll() }
        main.removeCallbacks(healthTick)
        main.postDelayed(healthTick, HEALTH_TICK_MS)
        openWs()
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
                // 这里顺手把探活提前一发，顺便把宽限恢复成默认值。
                deadGraceMs = 30_000L
                main.removeCallbacks(healthTick)
                main.postDelayed(healthTick, HEALTH_TICK_MS)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handle(text)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w("RoomClient", "ws failure: ${t.message}")
                // 注意：这里不能停看门狗。WS 连不上往往就是隧道死了的第一现场，
                // 停掉探活等于把自救的最后一条路也堵上（2.6.18 就是这么卡住的）。
                ws = null
                if (response?.code == 401) {
                    stopped = true
                    post { listener?.onError("口令不对，检查访问口令") }
                    return
                }
                scheduleReconnect()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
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

    /**
     * 走同一条隧道打一发 /api/health。
     *
     * 判死条件改成「连续失败 ≥2 次 **且** 距离上次成功超过宽限期」：
     * 单看失败次数，隧道只是慢一点（比如切网后 DERP 换路要十几秒）也会被
     * 误判成死掉，然后把好好的隧道重启一遍；单看时间，又会让长时间挂着
     * 但一直没请求的场景永远不检查。两个一起才既灵敏又不乱动。
     */
    private fun probeHealth() {
        val req = Request.Builder().url("$base/api/health")
            .header("x-token", token)
            .build()
        val call = api.newCall(req)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                onLinkFail("请求没过：${e.message}")
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    when {
                        it.isSuccessful -> onLinkOk()
                        // 口令 / 身份不对跟隧道没关系，重启一百次也没用。
                        it.code == 401 || it.code == 403 -> {
                            onLinkOk()
                            post { listener?.onError("服务端拒绝：口令或 tailnet 身份不对") }
                        }
                        else -> onLinkFail("返回 ${it.code}")
                    }
                }
            }
        })
    }

    private fun onLinkOk() {
        healthFails = 0
        deadSince = 0L
        deadGraceMs = 30_000L
    }

    private fun onLinkFail(reason: String) {
        if (stopped) return
        val now = System.currentTimeMillis()
        healthFails += 1
        if (deadSince == 0L) deadSince = now
        val bad = now - deadSince
        Log.w("RoomClient", "链路检查失败（第 $healthFails 次，已连续 $bad ms）：$reason")
        if (healthFails < 2 || bad < deadGraceMs) return
        restartLink("连续探活失败 ${bad / 1000}s")
    }

    /**
     * 链路判死：断 WS、清状态、重启隧道，然后马上重连。
     *
     * 本地 socket 可能还好着（ESTABLISHED、界面显示「已连接」），但对面的包
     * 已经没人收了。不主动重启的话，用户发出去的话一条都不到，聊天框也永远
     * 不更新——12-03 一整天都是这个症状。
     */
    private fun restartLink(reason: String) {
        if (stopped) return
        deadSince = 0L
        healthFails = 0
        runCatching { ws?.cancel() }
        ws = null
        val now = System.currentTimeMillis()
        // 两分钟内最多重启一次隧道，免得「连不上 → 重启 → 连不上」自己转圈。
        if (tunnelRestart == null || now - lastRestartAt <= 120_000) {
            post { listener?.onStatus("连接断开，正在重连…", false) }
            scheduleReconnect()
            return
        }
        lastRestartAt = now
        Log.w("RoomClient", "链路判死，重启隧道：$reason")
        // 隧道要换一条新的本地代理连接，池里那些握在旧代理上的 socket 全得扔掉，
        // 否则重连上去的还是「写得进、读不回」的僵尸。
        runCatching { http.connectionPool.evictAll() }
        runCatching { api.connectionPool.evictAll() }
        post { listener?.onStatus("隧道没响应，正在重启…", false) }
        runCatching { tunnelRestart?.invoke() }
        scheduleReconnect()
    }

    private fun scheduleReconnect() {
        if (stopped) return
        retry = (retry + 1).coerceAtMost(8)
        val delay = (400L * retry).coerceAtMost(5000L)
        post { listener?.onStatus("连接断开，正在重连…", false) }
        main.postDelayed({ openWs() }, delay)
    }

    private companion object {
        /** 探活间隔。15 秒一次，判死最快 30 秒内，切网后 8 秒。 */
        const val HEALTH_TICK_MS = 15_000L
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
        fetchBitmap(url, onBitmap)
    }

    /**
     * 正文里的图。src 就是 markdown 里写的那条地址（可能是这台电脑上的绝对
     * 路径），手机读不到，所以整段交给服务端去读（/api/media）。
     *
     * 带一层内存缓存：列表滚动时同一张图会被反复绑定，没有缓存的话每滑回来
     * 一次就重下一遍——8MB 的截图能把流量和内存都吃掉。
     */
    fun loadMedia(src: String, onBitmap: (android.graphics.Bitmap) -> Unit,
                  onFail: (String) -> Unit = {}) {
        mediaCache.get(src)?.let { onBitmap(it); return }
        val enc = { s: String -> java.net.URLEncoder.encode(s, "UTF-8") }
        var url = "$base/api/media?src=${enc(src)}&token=${enc(token)}"
        if (deviceToken.isNotBlank()) url += "&device_token=${enc(deviceToken)}"
        fetchBitmap(url, { bmp ->
            mediaCache.put(src, bmp)
            onBitmap(bmp)
        }, onFail)
    }

    /** 正文图片的内存缓存，按张数算（24 张足够铺满一屏来回滑） */
    private val mediaCache = object : android.util.LruCache<String, android.graphics.Bitmap>(24) {}

    private fun fetchBitmap(url: String, onBitmap: (android.graphics.Bitmap) -> Unit,
                            onFail: (String) -> Unit = {}) {
        val req = Request.Builder().url(url).build()
        api.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) = onFail(e.message ?: "网络不通")
            override fun onResponse(call: Call, response: Response) {
                response.use {
                    if (!it.isSuccessful) {
                        onFail("HTTP ${it.code}")
                        return
                    }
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

    /**
     * 回答 agent 的「选择题」。
     *
     * 和 send 一样必须有超时：服务端只是在等这条回答，正常几十毫秒就返回；
     * 隧道半死时不给超时，用户点了按钮却什么反馈都没有，只会以为点漏了。
     * 409 是「这条选择已经过期」（agent 不在等它了），要如实说，别当成网络错。
     */
    fun answer(id: Long, choice: Int, onDone: (String?) -> Unit) {
        val body = JSONObject().put("id", id).put("choice", choice).toString()
        val req = Request.Builder()
            .url("$base/api/answer")
            .header("x-token", token)
            .post(body.toRequestBody(jsonType))
            .build()
        val call = api.newCall(req)
        call.timeout().timeout(15, TimeUnit.SECONDS)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { onDone(e.message ?: "网络错误") }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    when {
                        it.isSuccessful -> post { onDone(null) }
                        it.code == 409 -> post { onDone("这条选择已经过期") }
                        it.code == 401 -> post { onDone("口令不对") }
                        else -> post { onDone("服务端返回 ${it.code}") }
                    }
                }
            }
        })
    }

    /**
     * 回答选择题（新格式）：支持多选、自定义答案、跳过。
     * 老的 answer(id, choice) 保留，给还没改的地方兜底。
     */
    fun answer(id: Long, choices: List<Int>, custom: String, dismiss: Boolean,
               onDone: (String?) -> Unit) {
        val body = JSONObject()
            .put("id", id)
            .put("choices", org.json.JSONArray().apply { choices.forEach { put(it) } })
            .put("custom", custom)
            .put("dismiss", dismiss)
            .toString()
        val req = Request.Builder()
            .url("$base/api/answer")
            .header("x-token", token)
            .post(body.toRequestBody(jsonType))
            .build()
        val call = api.newCall(req)
        call.timeout().timeout(15, TimeUnit.SECONDS)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { onDone(e.message ?: "网络错误") }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    when {
                        it.isSuccessful -> post { onDone(null) }
                        it.code in listOf(409, 404) -> post { onDone("这条选择已经过期") }
                        it.code == 401 -> post { onDone("口令不对") }
                        else -> post { onDone("服务端返回 ${it.code}") }
                    }
                }
            }
        })
    }

    /**
     * 权限审批：允许/拒绝一条危险指令。和 answer 一样不能长超时——
     * 手机信号差时 15 秒还没回就当没送出去，让用户能再点一次。
     */
    fun approve(id: Long, allow: Boolean, onDone: (String?) -> Unit) {
        val body = JSONObject().put("id", id).put("allow", allow).toString()
        val req = Request.Builder()
            .url("$base/api/approve")
            .header("x-token", token)
            .post(body.toRequestBody(jsonType))
            .build()
        val call = api.newCall(req)
        call.timeout().timeout(15, TimeUnit.SECONDS)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { onDone(e.message ?: "网络错误") }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    when {
                        it.isSuccessful -> post { onDone(null) }
                        it.code == 409 || it.code == 404 -> post { onDone("这条审批已经处理过了") }
                        it.code == 401 -> post { onDone("口令不对") }
                        else -> post { onDone("服务端返回 ${it.code}") }
                    }
                }
            }
        })
    }

    /** 查这个 turn 的文件改动。没有快照时 available=false，UI 别显示回滚。 */
    fun checkpoint(taskId: String, onDone: (JSONObject?, String?) -> Unit) {
        val req = Request.Builder()
            .url("$base/api/tasks/" + java.net.URLEncoder.encode(taskId, "UTF-8") + "/checkpoint")
            .header("x-token", token)
            .get().build()
        val call = api.newCall(req)
        call.timeout().timeout(15, TimeUnit.SECONDS)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { onDone(null, e.message ?: "网络错误") }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val text = it.body?.string().orEmpty()
                    when {
                        it.isSuccessful -> post {
                            onDone(runCatching { JSONObject(text) }.getOrNull(), null)
                        }
                        it.code == 401 -> post { onDone(null, "口令不对") }
                        else -> post { onDone(null, "服务端返回 ${it.code}") }
                    }
                }
            }
        })
    }

    /** 回滚到任务开始前。成功返回 (null, 结果文案)，失败返回 (错误, null)。 */
    fun rollback(taskId: String, onDone: (String?, String?) -> Unit) {
        val req = Request.Builder()
            .url("$base/api/tasks/" + java.net.URLEncoder.encode(taskId, "UTF-8") + "/rollback")
            .header("x-token", token)
            .post("{}".toRequestBody(jsonType))
            .build()
        val call = api.newCall(req)
        call.timeout().timeout(20, TimeUnit.SECONDS)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { onDone(e.message ?: "网络错误", null) }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val text = it.body?.string().orEmpty()
                    if (it.isSuccessful) {
                        val msg = runCatching { JSONObject(text).optString("message") }
                            .getOrDefault("已回滚")
                        post { onDone(null, msg) }
                    } else {
                        post { onDone("服务端返回 ${it.code}", null) }
                    }
                }
            }
        })
    }

    /**
     * 撤回一条还在排队的任务。成功返回 (null, "已撤回")，失败返回 (原因, null)。
     *
     * 服务端只对 queued 有效：已经在跑的那条它撤不回来，会用 409 说清楚原因。
     * 所以这里要把 detail 原样带出来——「已经在跑了，撤不回来」比「服务端返回 409」
     * 有用得多。
     */
    fun cancelTask(taskId: String, onDone: (String?, String?) -> Unit) {
        val req = Request.Builder()
            .url("$base/api/tasks/" + java.net.URLEncoder.encode(taskId, "UTF-8") + "/cancel")
            .header("x-token", token)
            .post("{}".toRequestBody(jsonType))
            .build()
        val call = api.newCall(req)
        call.timeout().timeout(15, TimeUnit.SECONDS)
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                post { onDone(e.message ?: "网络错误", null) }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val text = it.body?.string().orEmpty()
                    if (it.isSuccessful) {
                        post { onDone(null, "已撤回") }
                    } else {
                        val why = runCatching { JSONObject(text).optString("detail") }
                            .getOrDefault("")
                        post { onDone(why.ifBlank { "服务端返回 ${it.code}" }, null) }
                    }
                }
            }
        })
    }

    private fun post(block: () -> Unit) {
        main.post(block)
    }
}
