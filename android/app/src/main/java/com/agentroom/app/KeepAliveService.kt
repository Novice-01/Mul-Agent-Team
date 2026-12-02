package com.agentroom.app

import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.IBinder
import androidx.core.content.ContextCompat

/**
 * 一个只做一件事的前台服务：让进程别被系统冻住，这样 App 退到后台时
 * 那条 WebSocket 还能收消息，任务跑完才能弹通知。
 *
 * 为什么非得要它：Android 8 之后后台进程会被 Doze 掐掉网络，几十秒内连接就死。
 * 没有 FCM（服务端在家里电脑上，没有 Google 推送通道），只能靠前台服务续命。
 * 代价是通知栏常驻一条——这是 Android 的规矩，不是我们偷懒。
 *
 * 它不持有连接：连接还在 MainActivity 里，服务只负责「别让进程睡着」。
 * 所以 App 被划掉之后服务也会走（START_NOT_STICKY），不会出现
 * 「通知说正在保持连接，其实早就断了」这种假象。
 */
class KeepAliveService : Service() {

    override fun onCreate() {
        super.onCreate()
        Notifier.ensureChannels(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // 必须先挂通知再干活：Android 8 起，startForegroundService 之后
        // 5 秒内不调用 startForeground 会 ANR 崩掉（ForegroundServiceDidNotStartInTime）。
        startForeground(Notifier.ID_KEEP, Notifier.keepAlive(this, connected = true))
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        fun start(ctx: Context) {
            runCatching { ContextCompat.startForegroundService(ctx, Intent(ctx, KeepAliveService::class.java)) }
        }

        fun stop(ctx: Context) {
            runCatching { ctx.stopService(Intent(ctx, KeepAliveService::class.java)) }
        }
    }
}
