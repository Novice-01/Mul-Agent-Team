package com.agentroom.app

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

/**
 * 通知只做两件事：
 *   1. 前台服务那条「保持连接中」——想在后台收推送，Android 要这个代价
 *   2. 任务结束——干完了、挂了、被判超时，都算。点一下回到会话
 *
 * 没有 FCM：服务端在家里那台电脑上，没有 Google 的推送通道可用。所以后台能不能
 * 通知到，取决于进程还在不在。前台服务就是为了让它别被系统冻住。
 */
object Notifier {

    private const val CH_KEEP = "keepalive"
    private const val CH_TASK = "task"

    const val ID_KEEP = 1001
    private const val ID_TASK_BASE = 2000

    /** 已经弹过的任务通知 id。回到前台时按这个清，不能 cancelAll——会把常驻那条也带走。 */
    private val posted = mutableSetOf<Int>()

    fun ensureChannels(ctx: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        // IMPORTANCE_MIN：常驻那条不该响、不该弹，只需要「看得见」。
        nm.createNotificationChannel(
            NotificationChannel(CH_KEEP, ctx.getString(R.string.notif_ch_keep), NotificationManager.IMPORTANCE_MIN)
                .apply {
                    description = ctx.getString(R.string.notif_ch_keep_desc)
                    setShowBadge(false)
                }
        )
        nm.createNotificationChannel(
            NotificationChannel(CH_TASK, ctx.getString(R.string.notif_ch_task), NotificationManager.IMPORTANCE_DEFAULT)
                .apply { description = ctx.getString(R.string.notif_ch_task_desc) }
        )
    }

    fun allowed(ctx: Context): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) return false
        return NotificationManagerCompat.from(ctx).areNotificationsEnabled()
    }

    fun openApp(ctx: Context): PendingIntent {
        val i = Intent(ctx, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        var flags = PendingIntent.FLAG_UPDATE_CURRENT
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags = flags or PendingIntent.FLAG_IMMUTABLE
        }
        return PendingIntent.getActivity(ctx, 0, i, flags)
    }

    /** 常驻通知的内容。服务端连没连上都由调用方决定文案，别在这儿撒谎说「已连接」。 */
    fun keepAlive(ctx: Context, connected: Boolean): android.app.Notification {
        ensureChannels(ctx)
        val text = ctx.getString(if (connected) R.string.notif_keep_on else R.string.notif_keep_off)
        return NotificationCompat.Builder(ctx, CH_KEEP)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(ctx.getString(R.string.notif_keep_title))
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setPriority(NotificationCompat.PRIORITY_MIN)
            .setContentIntent(openApp(ctx))
            .build()
    }

    /** 任务结束。status 只有 done / failed / superseded 三种，别的按「结束」处理。 */
    fun taskEnd(ctx: Context, agent: String, status: String, text: String, task: String) {
        if (!allowed(ctx)) return
        ensureChannels(ctx)
        val title = when (status) {
            "failed" -> ctx.getString(R.string.notif_task_failed, agent)
            "done" -> ctx.getString(R.string.notif_task_done, agent)
            else -> ctx.getString(R.string.notif_task_other, agent)
        }
        val fallback = if (status == "failed") {
            ctx.getString(R.string.notif_task_failed_hint)
        } else ctx.getString(R.string.notif_task_done_hint)
        val body = firstLine(text).ifEmpty { fallback }

        val id = ID_TASK_BASE + (task.hashCode() and 0x3ff)
        val n = NotificationCompat.Builder(ctx, CH_TASK)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(openApp(ctx))
            .build()
        try {
            NotificationManagerCompat.from(ctx).notify(id, n)
            posted += id
        } catch (e: SecurityException) {
            // 用户刚在设置里把通知关了，或者 33+ 没给权限。不该为这个崩。
        }
    }

    /** 回到前台就把任务通知清掉：人已经看见了，别留在通知栏里当噪音。 */
    fun clearTasks(ctx: Context) {
        if (posted.isEmpty()) return
        val nm = NotificationManagerCompat.from(ctx)
        posted.forEach { runCatching { nm.cancel(it) } }
        posted.clear()
    }

    private fun firstLine(text: String): String =
        text.lineSequence().map { it.trim() }.firstOrNull { it.isNotEmpty() }
            ?.take(140) ?: ""
}
