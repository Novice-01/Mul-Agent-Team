package com.agentroom.app

import android.os.Handler
import android.os.Looper
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.net.InetSocketAddress
import java.net.Proxy
import java.util.concurrent.TimeUnit

/** 拿一次性配对码换取设备令牌。只在身份校验通过后才调用。 */
class PairingClient(baseUrl: String, proxyHost: String, proxyPort: Int) {
    private val url = baseUrl.trimEnd('/') + "/api/pair"
    private val main = Handler(Looper.getMainLooper())
    private val http = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .apply {
            if (proxyPort > 0) proxy(Proxy(Proxy.Type.HTTP, InetSocketAddress(proxyHost, proxyPort)))
        }
        .build()

    fun pair(code: String, done: (token: String?, error: String?) -> Unit) {
        val body = JSONObject()
            .put("code", code.trim().uppercase())
            .put("label", "AgentRoom 手机")
            .toString()
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val req = Request.Builder().url(url).post(body).build()
        http.newCall(req).enqueue(object : okhttp3.Callback {
            override fun onFailure(call: okhttp3.Call, e: java.io.IOException) {
                main.post { done(null, e.message ?: "网络错误") }
            }

            override fun onResponse(call: okhttp3.Call, response: okhttp3.Response) {
                val text = response.body?.string().orEmpty()
                main.post {
                    if (!response.isSuccessful) {
                        val msg = runCatching {
                            JSONObject(text).optString("detail", "配对失败")
                        }.getOrDefault("配对失败")
                        done(null, msg)
                    } else {
                        val token = runCatching {
                            JSONObject(text).optString("token")
                        }.getOrDefault("")
                        if (token.isBlank()) done(null, "服务端没返回令牌") else done(token, null)
                    }
                }
            }
        })
    }
}

