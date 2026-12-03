package com.agentroom.app.net

import android.graphics.BitmapFactory
import android.os.Handler
import android.os.Looper
import android.util.Log
import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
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

    private var http = buildClient(proxyHost, proxyPort)

    private val main = Handler(Looper.getMainLooper())
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    private var base = baseUrl.trimEnd('/')
    private var token = token
    private var deviceToken = deviceToken
    private var ws: WebSocket? = null
    private var retry = 0
    private var stopped = false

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
                post { listener?.onStatus("已连接", true) }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handle(text)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                Log.w("RoomClient", "ws failure: ${t.message}")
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
        http.newCall(req).enqueue(object : Callback {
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
        http.newCall(req).enqueue(object : Callback {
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
        http.newCall(req).enqueue(object : Callback {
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
        http.newCall(req).enqueue(object : Callback {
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
