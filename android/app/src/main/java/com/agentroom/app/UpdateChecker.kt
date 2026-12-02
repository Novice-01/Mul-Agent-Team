package com.agentroom.app

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import androidx.appcompat.app.AlertDialog
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * 应用内检查新版本。
 *
 * 走系统网络，不走内嵌 tsnet 的本地代理——那个代理只能进 tailnet，
 * 访问不了 api.github.com。这也是「更新检查」和「聊天连接」必须分两个
 * OkHttpClient 的原因。
 *
 * 公开仓库不用 token；GitHub 未认证限流 60 次/小时，所以启动时查一次、
 * 一天内不重复查，设置页可以手动强制查。
 */
class UpdateChecker(private val ctx: Context) {

    data class Release(val version: String, val apkUrl: String, val note: String)

    private val main = Handler(Looper.getMainLooper())
    private val sp = ctx.getSharedPreferences("agentroom_update", Context.MODE_PRIVATE)
    private val http = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(8, TimeUnit.SECONDS)
        .build()

    private val current: String get() = BuildConfig.VERSION_NAME

    /** 自动检查：24 小时内不重复。失败静默——不能因为 GitHub 连不上就弹窗烦人。 */
    fun checkIfDue() {
        if (System.currentTimeMillis() - sp.getLong(KEY_LAST, 0) < DAY_MS) return
        check(showUpToDate = false, onResult = null)
    }

    /** 手动检查：忽略节流，没新版本也给个回执，并带上回调让界面能显示结果。 */
    fun check(showUpToDate: Boolean = true, onResult: ((String) -> Unit)? = null) {
        sp.edit().putLong(KEY_LAST, System.currentTimeMillis()).apply()
        val req = Request.Builder()
            .url(API)
            .header("Accept", "application/vnd.github+json")
            .header("User-Agent", "AgentRoom-Android")
            .get()
            .build()
        http.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                main.post { onResult?.invoke("检查失败：${e.message ?: "网络错误"}") }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val body = it.body?.string().orEmpty()
                    if (!it.isSuccessful) {
                        main.post { onResult?.invoke("检查失败：服务端返回 ${it.code}") }
                        return
                    }
                    val rel = runCatching { parse(body) }.getOrNull()
                    main.post {
                        if (rel == null) {
                            onResult?.invoke("返回内容解析失败")
                        } else if (newer(rel.version, current)) {
                            onResult?.invoke("发现新版本 ${rel.version}")
                            showDialog(rel)
                        } else {
                            onResult?.invoke("已是最新版本 $current")
                            if (showUpToDate) showUpToDateDialog()
                        }
                    }
                }
            }
        })
    }

    private fun parse(body: String): Release {
        val o = JSONObject(body)
        val tag = o.optString("tag_name", "")
        val version = tag.removePrefix("v")
        val assets = o.optJSONArray("assets")
        var apk = ""
        if (assets != null) {
            for (i in 0 until assets.length()) {
                val a = assets.optJSONObject(i) ?: continue
                if (a.optString("name", "").endsWith(".apk")) {
                    apk = a.optString("browser_download_url", "")
                    break
                }
            }
        }
        return Release(version, apk, o.optString("name", tag))
    }

    /** 三段数字比较，认 v2.5.0 也认 2.5.1-beta 这类后缀。解析不了就不提示。 */
    fun newer(latest: String, current: String): Boolean {
        fun parts(s: String): List<Int>? = runCatching {
            Regex("""\d+""").findAll(s.substringBefore("-"))
                .map { it.value.toInt() }.toList().take(3)
        }.getOrNull()?.takeIf { it.isNotEmpty() }
        val a = parts(latest) ?: return false
        val b = parts(current) ?: return false
        for (i in 0 until 3) {
            val x = a.getOrElse(i) { 0 }
            val y = b.getOrElse(i) { 0 }
            if (x != y) return x > y
        }
        return false
    }

    private fun showDialog(rel: Release) {
        val builder = AlertDialog.Builder(ctx)
            .setTitle(ctx.getString(R.string.update_title, rel.version))
            .setMessage(ctx.getString(R.string.update_body, current, rel.version))
            .setNegativeButton(R.string.update_later, null)
        if (rel.apkUrl.isNotBlank()) {
            builder.setPositiveButton(R.string.update_download) { _, _ ->
                ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(rel.apkUrl))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
        } else {
            builder.setPositiveButton(R.string.update_open) { _, _ ->
                ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(RELEASES))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
        }
        builder.show()
    }

    private fun showUpToDateDialog() {
        AlertDialog.Builder(ctx)
            .setTitle(R.string.update_title_current)
            .setMessage(ctx.getString(R.string.update_no_new, current))
            .setPositiveButton(android.R.string.ok, null)
            .show()
    }

    companion object {
        private const val API = "https://api.github.com/repos/Novice-01/Mul-Agent-Team/releases/latest"
        private const val RELEASES = "https://github.com/Novice-01/Mul-Agent-Team/releases"
        private const val KEY_LAST = "last_check"
        private const val DAY_MS = 24 * 60 * 60 * 1000L
    }
}
