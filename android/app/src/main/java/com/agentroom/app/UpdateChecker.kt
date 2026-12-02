package com.agentroom.app

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.core.content.FileProvider
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * 应用内检查并安装新版本。
 *
 * 检查走 GitHub 的 Release API，下载走 Release 里的 APK 资产——GitHub 只是
 * 「下载源」，更新流程本身在 App 里：下载到 cache/updates，再用 FileProvider
 * 把文件交给系统安装器。
 *
 * 为什么不能像桌面端那样自己替换：Android 不允许普通应用静默安装，安装动作
 * 必须由系统安装器完成、由用户点确认。能做到的上限就是「应用内下载 + 一键唤起
 * 安装器」，装完系统会提示「打开」。
 *
 * 走系统网络，不走内嵌 tsnet 的本地代理——那个代理只能进 tailnet，
 * 访问不了 api.github.com 和 Release 资产。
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

    /** 下载用另一个 client：读超时得长，APK 有 20 MB */
    private val dl = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .build()

    private var dlCall: Call? = null
    private var dlDialog: AlertDialog? = null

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
            builder.setPositiveButton(R.string.update_download) { _, _ -> download(rel) }
        } else {
            // 没有 APK 资产（比如只发了桌面端）才退回浏览器
            builder.setPositiveButton(R.string.update_open) { _, _ -> openInBrowser(rel.apkUrl) }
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

    // ------------------------------------------------------------ 下载

    private fun download(rel: Release) {
        val dir = File(ctx.cacheDir, "updates")
        dir.mkdirs()
        // 上一次没装成的包留着也没用，还占 20 MB
        dir.listFiles()?.forEach { if (it.isFile) it.delete() }

        val apk = File(dir, "AgentRoom-${rel.version}.apk")
        val part = File(dir, "AgentRoom-${rel.version}.apk.part")

        val bar = ProgressBar(ctx, null, android.R.attr.progressBarStyleHorizontal).apply {
            max = 100
            progress = 0
        }
        val label = TextView(ctx).apply {
            text = ctx.getString(R.string.update_starting)
            textSize = 13f
            setPadding(0, 0, 0, dp(12))
        }
        val box = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(16), dp(24), dp(4))
            addView(label, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            addView(bar, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        }

        dlDialog = AlertDialog.Builder(ctx)
            .setTitle(ctx.getString(R.string.update_downloading_title, rel.version))
            .setView(box)
            .setNegativeButton(R.string.update_cancel) { _, _ ->
                dlCall?.cancel()
                dlDialog = null
            }
            .setCancelable(false)
            .show()

        val req = Request.Builder()
            .url(rel.apkUrl)
            .header("User-Agent", "AgentRoom-Android")
            .get()
            .build()

        val call = dl.newCall(req)
        dlCall = call
        call.enqueue(object : Callback {
            override fun onFailure(c: Call, e: IOException) {
                part.delete()
                main.post {
                    dismissProgress()
                    // 用户自己点的取消，别再弹失败框
                    if (c.isCanceled()) return@post
                    failed(rel, e.message ?: "网络错误")
                }
            }

            override fun onResponse(c: Call, response: Response) {
                response.use {
                    if (!it.isSuccessful) {
                        main.post { dismissProgress(); failed(rel, "服务端返回 ${it.code}") }
                        return
                    }
                    val body = it.body ?: run {
                        main.post { dismissProgress(); failed(rel, "响应为空") }
                        return
                    }
                    val total = body.contentLength()
                    var lastPct = -1
                    var lastPost = 0L
                    try {
                        body.byteStream().use { input ->
                            part.outputStream().use { output ->
                                val buf = ByteArray(64 * 1024)
                                var done = 0L
                                while (true) {
                                    val n = input.read(buf)
                                    if (n < 0) break
                                    output.write(buf, 0, n)
                                    done += n
                                    val pct = if (total > 0) ((done * 100) / total).toInt() else -1
                                    val now = System.currentTimeMillis()
                                    // 每 1% 或每 300ms 刷一次，别把主线程刷爆
                                    if (pct != lastPct || now - lastPost > 300) {
                                        lastPct = pct
                                        lastPost = now
                                        main.post { updateProgress(bar, label, pct, done, total) }
                                    }
                                }
                            }
                        }
                        if (!part.renameTo(apk)) {
                            part.copyTo(apk, overwrite = true)
                            part.delete()
                        }
                    } catch (e: Exception) {
                        part.delete()
                        main.post { dismissProgress(); failed(rel, e.message ?: "写入失败") }
                        return
                    }
                    main.post {
                        dismissProgress()
                        verifyAndInstall(apk, rel)
                    }
                }
            }
        })
    }

    private fun updateProgress(bar: ProgressBar, label: TextView, pct: Int, done: Long, total: Long) {
        if (total > 0) {
            bar.isIndeterminate = false
            bar.progress = pct.coerceIn(0, 100)
            label.text = ctx.getString(R.string.update_progress, pct, size(done), size(total))
        } else {
            // 没有 Content-Length（分块传输）就只报已下载多少
            bar.isIndeterminate = true
            label.text = ctx.getString(R.string.update_progress_unknown, size(done))
        }
    }

    private fun dismissProgress() {
        dlDialog?.dismiss()
        dlDialog = null
        dlCall = null
    }

    /** 下完先确认这确实是本应用的包，再交给系统安装器 */
    private fun verifyAndInstall(apk: File, rel: Release) {
        if (!apk.isFile || apk.length() < 1024 * 1024) {
            apk.delete()
            failed(rel, ctx.getString(R.string.update_bad_file))
            return
        }
        val info = runCatching {
            ctx.packageManager.getPackageArchiveInfo(apk.absolutePath, 0)
        }.getOrNull()
        if (info == null || info.packageName != ctx.packageName) {
            apk.delete()
            failed(rel, ctx.getString(R.string.update_bad_file))
            return
        }
        // 签名不一致时系统只会弹「应用未安装」，用户根本不知道为什么。
        // 这里提前判断，直接说清楚「要先卸载一次」。
        if (!sameSignature(apk)) {
            showSignatureMismatch(rel)
            return
        }
        install(apk, rel)
    }

    /** 已装版本和下载包的签名是否一致。判断不了就当一致，交给系统。 */
    private fun sameSignature(apk: File): Boolean = try {
        val pm = ctx.packageManager
        @Suppress("DEPRECATION")
        val a = pm.getPackageArchiveInfo(apk.absolutePath, PackageManager.GET_SIGNATURES)?.signatures
        @Suppress("DEPRECATION")
        val b = pm.getPackageInfo(ctx.packageName, PackageManager.GET_SIGNATURES)?.signatures
        if (a == null || b == null) {
            true
        } else {
            a.size == b.size && a.indices.all { i ->
                a[i].toByteArray().contentEquals(b[i].toByteArray())
            }
        }
    } catch (e: Exception) {
        true
    }

    private fun showSignatureMismatch(rel: Release) {
        AlertDialog.Builder(ctx)
            .setTitle(R.string.update_sig_title)
            .setMessage(R.string.update_sig_body)
            .setPositiveButton(R.string.update_open_settings) { _, _ ->
                runCatching {
                    ctx.startActivity(
                        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            Uri.parse("package:${ctx.packageName}"))
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    )
                }
            }
            .setNeutralButton(R.string.update_browser) { _, _ -> openInBrowser(rel.apkUrl) }
            .setNegativeButton(R.string.update_later, null)
            .show()
    }

    private fun install(apk: File, rel: Release) {
        // Android 8+：每个应用单独授权「安装未知应用」，没开就跳设置页
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !ctx.packageManager.canRequestPackageInstalls()
        ) {
            val i = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${ctx.packageName}")
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            runCatching { ctx.startActivity(i) }
            AlertDialog.Builder(ctx)
                .setTitle(ctx.getString(R.string.update_title, rel.version))
                .setMessage(R.string.update_need_permission)
                .setPositiveButton(android.R.string.ok, null)
                .show()
            return
        }
        val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", apk)
        val i = Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        try {
            ctx.startActivity(i)
        } catch (e: Exception) {
            failed(rel, e.message ?: "无法打开安装器")
        }
    }

    private fun failed(rel: Release, why: String) {
        AlertDialog.Builder(ctx)
            .setTitle(R.string.update_failed_title)
            .setMessage(ctx.getString(R.string.update_download_failed, why))
            .setPositiveButton(R.string.update_retry) { _, _ -> download(rel) }
            .setNeutralButton(R.string.update_browser) { _, _ -> openInBrowser(rel.apkUrl) }
            .setNegativeButton(R.string.update_later, null)
            .show()
    }

    private fun openInBrowser(url: String) {
        if (url.isBlank()) return
        runCatching {
            ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }

    private fun size(bytes: Long): String = when {
        bytes >= 1024L * 1024L -> String.format("%.1f MB", bytes / 1024.0 / 1024.0)
        bytes >= 1024L -> String.format("%.0f KB", bytes / 1024.0)
        else -> "$bytes B"
    }

    private fun dp(v: Int): Int = (v * ctx.resources.displayMetrics.density).toInt()

    companion object {
        private const val API = "https://api.github.com/repos/Novice-01/Mul-Agent-Team/releases/latest"
        private const val KEY_LAST = "last_check"
        private const val DAY_MS = 24 * 60 * 60 * 1000L
    }
}
