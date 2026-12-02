package com.agentroom.app

import android.os.Handler
import android.os.Looper
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Proxy
import java.util.concurrent.TimeUnit

/**
 * 在 tailnet 里找服务端。
 *
 * 不给用户填地址：个人电脑没有域名也没有公网 IP，填 IP 这件事本身就不合理。
 * 思路是——已登录的 tailnet 里按服务端邮箱筛出候选设备，对每个候选的
 * MagicDNS 名和 IP 探活 /api/health，哪个通就用哪个。
 *
 * 探活走应用内 tsnet 开的本地代理，不占系统 VPN。主连接不参与，
 * 免得探测把正在跑的 WebSocket 打断。
 */
class ServerDiscovery(private val proxyPort: Int) {

    private val main = Handler(Looper.getMainLooper())
    private val http = OkHttpClient.Builder()
        .connectTimeout(3, TimeUnit.SECONDS)
        .readTimeout(3, TimeUnit.SECONDS)
        .proxy(Proxy(Proxy.Type.HTTP, InetSocketAddress("127.0.0.1", proxyPort)))
        .build()

    /**
     * @param peers tailnet 设备列表
     * @param email 服务端 tailnet 登录邮箱
     * @param done 找到则以 baseUrl 回调；否则 error
     */
    fun discover(peers: List<EmbeddedTailscale.TailnetPeer>, email: String,
                 done: (url: String?, error: String?) -> Unit) {
        val targets = ArrayList<String>()
        for (p in peers) {
            if (!p.loginName.equals(email, ignoreCase = true)) continue
            // DNS 名优先：IP 会变，MagicDNS 不会
            if (p.dnsName.isNotBlank()) targets.add("http://${p.dnsName.trimEnd('.')}:8090")
            for (ip in p.ips) {
                // tailnet 的 IPv6（fd7a:...）必须加方括号，不然 URL 解析会把
                // 冒号当成端口分隔符，OkHttp 直接报非法地址。
                val host = if (ip.contains(":")) "[$ip]" else ip
                targets.add("http://$host:8090")
            }
        }
        if (targets.isEmpty()) {
            main.post { done(null, "no_peers") }
            return
        }
        // 串行探活：并发会把同一条代理连接占满，也难判断哪个先通
        val seen = LinkedHashSet<String>()
        probeNext(targets, 0, seen, done)
    }

    private fun probeNext(targets: List<String>, index: Int, seen: LinkedHashSet<String>,
                          done: (String?, String?) -> Unit) {
        if (index >= targets.size) {
            main.post { done(null, "no_response") }
            return
        }
        val base = targets[index]
        if (!seen.add(base)) {
            probeNext(targets, index + 1, seen, done)
            return
        }
        val req = Request.Builder().url(base + "/api/health").get().build()
        http.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                probeNext(targets, index + 1, seen, done)
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    if (it.isSuccessful) {
                        main.post { done(base, null) }
                    } else {
                        probeNext(targets, index + 1, seen, done)
                    }
                }
            }
        })
    }
}
