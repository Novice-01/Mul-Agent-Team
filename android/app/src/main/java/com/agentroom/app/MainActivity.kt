package com.agentroom.app

import android.Manifest
import android.app.Dialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.drawable.BitmapDrawable
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.inputmethod.InputMethodManager
import android.widget.EditText
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import com.agentroom.app.net.Agent
import com.agentroom.app.net.Artifact
import com.agentroom.app.net.Msg
import com.agentroom.app.net.RoomClient
import com.agentroom.app.net.RoomListener
import com.agentroom.app.net.Step

/**
 * 群聊页。UI 照 QQ 群聊做的：白顶栏、灰底、右边蓝气泡、左边白气泡带名字。
 *
 * 网页版和这个 App 说的是同一套协议：
 *   GET /api/state、GET /api/messages（翻更早）、POST /api/send、WS /ws 收推送。
 */
class MainActivity : AppCompatActivity(), RoomListener {

    private lateinit var prefs: ServerConfig
    private lateinit var client: RoomClient
    private lateinit var adapter: ChatAdapter
    private lateinit var layoutManager: LinearLayoutManager
    private val ui = Handler(Looper.getMainLooper())

    private lateinit var list: RecyclerView
    private lateinit var olderView: TextView
    private lateinit var empty: View
    private lateinit var banner: TextView
    private lateinit var subtitle: TextView
    private lateinit var input: EditText
    private lateinit var btnSend: TextView
    private lateinit var newMsgs: TextView
    private lateinit var askPanel: AskPanel

    /**
     * 已经画在屏幕上、但服务端还没回执的自己那条消息（本地 id 是负数）。
     * 收到服务端广播的同内容消息时按它对掉，免得同一句话出现两遍。
     */
    private val pending = ArrayList<Pair<Long, String>>()

    /** 不在底部时新到的消息条数，用于「↓ N 条新消息」 */
    private var unread = 0
    private lateinit var btnMore: ImageButton
    private lateinit var panel: View
    private lateinit var scrim: View
    private lateinit var memberList: LinearLayout
    private lateinit var panelTitle: TextView

    private var agents: List<Agent> = emptyList()
    private var connected = false
    private var bootstrapped = false
    private var oldestId = 0L
    private var hasOlder = false
    private var loadingOlder = false
    private var panelOpen = false
    private var resumed = false
    private var askedNotif = false

    private var embeddedTs: EmbeddedTailscale? = null
    private var lastTsStatus: EmbeddedTailscale.Status? = null
    private var onTsStatus: ((EmbeddedTailscale.Status) -> Unit)? = null
    private var appliedProxyPort = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        prefs = ServerConfig(this)
        client = RoomClient(prefs.baseUrl, prefs.effectiveToken)
        client.listener = this

        bindViews()
        setupList()
        setupInput()
        setupPanel()
        watchNetwork()

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (panelOpen) closePanel() else finish()
            }
        })

        // 老版本可能存着「官方 Tailscale」配置（useTailscale=true）：它靠系统
        // Tailscale App 连通，新版统一走内嵌节点，就地迁移。纯口令配置保留原样，
        // 否则没登录过 tailnet 的老用户会被强行推进浏览器认证、直接断连。
        if (prefs.useTailscale && prefs.configured) {
            prefs.useTailscale = false
            prefs.useEmbeddedTs = true
        }
        if (prefs.useEmbeddedTs) ensureEmbeddedTs()
        if (prefs.configured) {
            connect()
            // 一天查一次；首次配置还没完成时不弹，免得挡住配置流程
            UpdateChecker(this).checkIfDue()
        } else showServerDialog(force = true)
    }

    override fun onStart() {
        super.onStart()
        if (!prefs.configured) return
        if (prefs.keepAlive) {
            askNotificationPermission()
            KeepAliveService.start(this)
        }
        client.start()
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        Notifier.clearTasks(this)   // 人已经看见会话了，通知栏别再留着
        // 切回前台也查一次（内部 24 小时节流，不会每次都请求）
        if (prefs.configured) UpdateChecker(this).checkIfDue()
    }

    override fun onPause() {
        resumed = false
        super.onPause()
    }

    override fun onStop() {
        super.onStop()
        // 开着后台保活就不能断：断了就收不到「干完了」，前台服务也白挂。
        // 关掉保活就照旧——退到后台即断开，省电。
        if (!prefs.keepAlive) client.stop()
    }

    override fun onDestroy() {
        // 连接归 Activity 所有：它没了就一起收掉，不能留一条「正在保持连接」
        // 的通知挂在通知栏里，其实什么也没连着。
        netCallback?.let { cb ->
            runCatching { getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(cb) }
            netCallback = null
        }
        client.stop()
        KeepAliveService.stop(this)
        Notifier.clearTasks(this)
        embeddedTs?.stop()
        embeddedTs = null
        super.onDestroy()
    }

    private fun askNotificationPermission() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
            == PackageManager.PERMISSION_GRANTED
        ) return
        if (askedNotif) return
        askedNotif = true
        requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1001)
    }

    // ------------------------------------------------------------ 应用内 Tailscale

    /**
     * 盯着系统默认网络的变化。
     *
     * 内嵌 tsnet 的包是从「启动那一刻的网卡」发出去的。Wi-Fi 掉到蜂窝、换个
     * 热点、地铁隧道里断一下又回来，Go 侧的 socket 还绑在旧网卡上：本地状态
     * 照旧 Running、界面照旧「已连接」，可包一条都出不去，Mac 那边看到的
     * 就是「这台手机 offline」。12-03 23:30 就是这么断的——不是服务端的问题，
     * 手机侧最后一条心跳停在 23:30:00，之后只能靠重装/重开 App 才恢复。
     * 现在换网立刻收紧探活宽限，真不通就自动重启隧道。
     */
    private var netCallback: ConnectivityManager.NetworkCallback? = null

    private fun watchNetwork() {
        if (netCallback != null) return
        val cm = getSystemService(ConnectivityManager::class.java) ?: return
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                if (!prefs.configured) return
                ui.post { client.onNetworkChanged() }
            }
        }
        runCatching { cm.registerDefaultNetworkCallback(cb) }
        netCallback = cb
    }

    private fun ensureEmbeddedTs(): EmbeddedTailscale {
        embeddedTs?.let { return it }
        val ts = EmbeddedTailscale(this)
        embeddedTs = ts
        ts.start { s ->
            lastTsStatus = s
            onTsStatus?.invoke(s)
            if (s.ready && s.proxyPort > 0 && s.proxyPort != appliedProxyPort) {
                appliedProxyPort = s.proxyPort
                // OkHttp 客户端换了，旧 socket 也一起断掉重连
                client.stop()
                client.reconfigure(prefs.baseUrl, prefs.effectiveToken, "127.0.0.1", s.proxyPort, prefs.deviceToken)
                client.start()
            }
        }
        return ts
    }

    /**
     * 连之前先问内嵌 tsnet：目标 IP / MagicDNS 对应的 tailnet 登录邮箱是不是我配置的那个。
     * 不匹配就根本不发请求，口令和令牌都不会交出去。
     */
    private fun verifyServerIdentity(): Boolean {
        if (!prefs.useEmbeddedTs || prefs.expectedServerEmail.isBlank()) return true
        val host = runCatching { android.net.Uri.parse(prefs.baseUrl).host }.getOrNull()
        if (host.isNullOrBlank()) {
            toast("服务器地址里没有主机名")
            return false
        }
        val peer = embeddedTs?.peerIdentity(host)
        if (peer?.ok != true ||
            !peer.loginName.equals(prefs.expectedServerEmail, ignoreCase = true)
        ) {
            toast(getString(R.string.ts_server_identity_mismatch, peer?.loginName ?: "未知"))
            return false
        }
        return true
    }

    private fun tsLabel(s: EmbeddedTailscale.Status?): String = when {
        s == null -> getString(R.string.ts_waiting)
        // ready 是最硬的判据。auth_url 可能还挂在上一轮登录的状态里没清掉，
        // 先判它会把「已经连上」误报成「去浏览器认证」——2.6.6 就卡在这里。
        s.ready -> getString(R.string.ts_ready, s.ips.firstOrNull() ?: s.dnsName)
        s.expired -> getString(R.string.ts_expired)
        s.error.isNotBlank() -> s.error
        // 卡在认证页十有八九不是「没点授权」，而是到控制平面的连接断了。
        // 把真正的拨号错误摆出来，别让人一直以为是自己操作的问题。
        s.authUrl.isNotBlank() && s.dialError.isNotBlank() ->
            getString(R.string.ts_auth_no_net, s.dialError)
        s.authUrl.isNotBlank() -> getString(R.string.ts_open_browser)
        s.state == "not-started" -> getString(R.string.ts_not_started)
        s.state == "NeedsLogin" -> getString(R.string.ts_waiting)
        s.state == "Starting" -> getString(R.string.ts_starting)
        else -> getString(R.string.ts_status, s.state.ifBlank { "未知" })
    }

    // ------------------------------------------------------------ 骨架

    private fun bindViews() {
        list = findViewById(R.id.list)
        olderView = findViewById(R.id.older)
        empty = findViewById(R.id.empty)
        banner = findViewById(R.id.banner)
        subtitle = findViewById(R.id.subtitle)
        input = findViewById(R.id.input)
        btnSend = findViewById(R.id.btnSend)
        btnMore = findViewById(R.id.btnMore)
        newMsgs = findViewById(R.id.newMsgs)
        panel = findViewById(R.id.panel)
        scrim = findViewById(R.id.scrim)
        memberList = findViewById(R.id.memberList)
        panelTitle = findViewById(R.id.panelTitle)

        findViewById<ImageButton>(R.id.btnMembers).setOnClickListener { openPanel() }
        findViewById<ImageButton>(R.id.btnSettings).setOnClickListener {
            showServerDialog(force = false)
        }
        findViewById<ImageButton>(R.id.btnPanelClose).setOnClickListener { closePanel() }
        scrim.setOnClickListener { closePanel() }
        banner.setOnClickListener { showServerDialog(force = false) }
    }

    private fun setupList() {
        askPanel = AskPanel(findViewById(android.R.id.content), client,
            onAnswered = { id -> adapter.rebind(id) },
            toast = { msg -> toast(msg) })
        adapter = ChatAdapter(
            { m -> messageActions(m) },
            { a, inline -> openArtifact(a, inline) },
            { a, iv -> client.loadThumb(a.id) { bmp ->
                iv.post { if (iv.tag == a.id) iv.setImageBitmap(bmp) }
            } },
            // 正文里的图：服务端替手机读这台电脑上的文件（见 /api/media）
            { src, iv ->
                client.loadMedia(
                    src,
                    onBitmap = { bmp ->
                        iv.post { if (iv.tag == src) iv.setImageBitmap(bmp) }
                    },
                    onFail = { why ->
                        iv.post { if (iv.tag == src) previewImageFallback(src, why) }
                    },
                )
            },
            { src, iv -> showImage(src, iv) },
            { m, choice ->
                client.answer(m.id, choice) { err ->
                    if (err != null) {
                        toast("选择没送出去：$err")
                        adapter.rebind(m.id)
                    }
                }
            },
            { id, allow ->
                client.approve(id, allow) { err ->
                    if (err != null) {
                        toast("审批没送出去：$err")
                        adapter.rebind(id)
                    }
                }
            },
        )
        layoutManager = LinearLayoutManager(this).apply { stackFromEnd = true }
        list.layoutManager = layoutManager
        list.adapter = adapter
        list.itemAnimator = null   // 流式输出时默认动画会让气泡来回跳
        olderView.setOnClickListener { loadEarlier() }

        newMsgs.setOnClickListener {
            unread = 0
            newMsgs.visibility = View.GONE
            scrollToBottom()
        }
        list.addOnScrollListener(object : RecyclerView.OnScrollListener() {
            override fun onScrolled(recyclerView: RecyclerView, dx: Int, dy: Int) {
                if (unread > 0 && atBottom()) {
                    unread = 0
                    newMsgs.visibility = View.GONE
                }
                // 胶囊是浮层，不跟着滚，所以每次滚动都要重算它该不该露
                syncOlderPill()
            }
        })
    }

    private fun setupInput() {
        btnSend.setOnClickListener { send(input.text.toString()) }

        // 「+」留给上传文件等扩展，和微信一样弹一个底部面板；快捷指令已经在输入框上方常显
        btnMore.setOnClickListener { showMoreSheet() }

        // 快捷指令只往输入框里塞前缀，不替你发出去——发之前还能改
        findViewById<TextView>(R.id.qCodex).setOnClickListener { prefix("/c ") }
        findViewById<TextView>(R.id.qWorkbuddy).setOnClickListener { prefix("/w ") }
        findViewById<TextView>(R.id.qAntigravity).setOnClickListener { prefix("/a ") }
    }

    private fun prefix(p: String) {
        // 快捷行常显后，用户可能已经打了一半再点：只换前缀，别把正文冲掉
        val cur = input.text.toString()
        val body = if (cur.startsWith("/c ") || cur.startsWith("/w ") || cur.startsWith("/a ")) {
            cur.substring(3)
        } else {
            cur
        }
        val next = p + body
        input.setText(next)
        input.setSelection(next.length)
        input.requestFocus()
        showKeyboard()
    }

    /** 「+」的扩展位：先只放上传文件占位，后续往这里加拍照、文件等。 */
    private fun showMoreSheet() {
        hideKeyboard()
        val sheet = com.google.android.material.bottomsheet.BottomSheetDialog(this)
        val view = layoutInflater.inflate(R.layout.sheet_more, null)
        view.findViewById<View>(R.id.moreUpload).setOnClickListener {
            sheet.dismiss()
            Toast.makeText(this, R.string.more_upload_todo, Toast.LENGTH_SHORT).show()
        }
        sheet.setContentView(view)
        sheet.show()
    }

    // ------------------------------------------------------------ 连接

    private fun connect() {
        bootstrapped = false
        oldestId = 0L
        hasOlder = false
        loadingOlder = false
        syncOlderPill()
        adapter.clear()
        syncEmpty()
        setSubtitle(getString(R.string.status_connecting))
        if (!verifyServerIdentity()) return
        // 链路判死时把 tsnet 重启一次（详见 RoomClient.restartLink）。
        client.tunnelRestart = {
            ui.post {
                if (prefs.useEmbeddedTs) {
                    runCatching { ensureEmbeddedTs().restart("链路检查连续失败") }
                }
            }
        }
        val proxyHost = if (prefs.useEmbeddedTs && appliedProxyPort > 0) "127.0.0.1" else null
        client.reconfigure(prefs.baseUrl, prefs.effectiveToken, proxyHost, appliedProxyPort,
            prefs.deviceToken)
        client.start()
        // 兜底：WS 通不了（比如被中间的代理掐了）时，至少还能把历史拉下来
        ui.postDelayed({
            if (!bootstrapped && prefs.configured) client.fetchState()
        }, 2500)
    }

    // ------------------------------------------------------------ 收

    override fun onBootstrap(messages: List<Msg>, agents: List<Agent>) {
        bootstrapped = true
        this.agents = agents
        adapter.replaceAll(messages)
        oldestId = messages.firstOrNull()?.id ?: 0L
        hasOlder = oldestId > 0
        syncOlderPill()
        syncEmpty()
        renderMembers()
        renderSubtitle()
        scrollToBottom()
        // 重连时服务端可能还在等一道题的答案：从历史里把最后一条未答的 ask 恢复出来
        messages.lastOrNull { it.isAsk }?.let { askPanel.show(it) }
    }

    override fun onMessage(m: Msg) {
        // 自己刚发的那条：先撤掉本地占位气泡，再按服务端这条渲染。
        if (m.mine) {
            val hit = pending.firstOrNull { it.second == m.content }
            if (hit != null) {
                pending.remove(hit)
                adapter.remove(hit.first)
                adapter.append(m)
                syncEmpty()
                scrollToBottom()
                return
            }
        }
        if (m.isAsk) askPanel.show(m)   // 选择题走输入区上方的常驻面板
        val stick = atBottom()
        adapter.append(m)
        syncEmpty()
        if (stick) {
            scrollToBottom()
        } else {
            unread++
            newMsgs.text = getString(R.string.new_messages, unread)
            newMsgs.visibility = View.VISIBLE
        }
    }

    override fun onChunk(id: Long, text: String) {
        val stick = atBottom()
        adapter.updateText(id, text, append = true)
        if (stick) scrollToBottom()
    }

    override fun onFinal(id: Long, text: String, fmt: String, steps: List<Step>) {
        askPanel.clear(id)   // 答完（或服务端改成纯文本）就收起面板
        val stick = atBottom()
        adapter.finish(id, text, fmt, steps)
        if (stick) scrollToBottom()
    }

    override fun onTaskEnd(agent: String, status: String, text: String, task: String) {
        // 正看着屏幕就不用响了：聊天窗里已经在刷，通知只会多一次打扰。
        if (resumed) return
        val name = agents.firstOrNull { it.id == agent }?.name ?: agent
        Notifier.taskEnd(this, name, status, text, task)
    }

    override fun onAgents(agents: List<Agent>) {
        this.agents = agents
        renderMembers()
        renderSubtitle()
    }

    override fun onStatus(text: String, connected: Boolean) {
        this.connected = connected
        banner.visibility = if (connected) View.GONE else View.VISIBLE
        // 断线要说清是「服务端没起」还是「手机这条隧道不通」——只写「连接断开」
        // 的话，用户只能反复点重试，看不到到底是 tailnet 掉了还是 Mac 没开。
        // tsnet 自己报 ready 的时候没有可解释的原因，就用客户端给的文案
        // （「隧道没响应，正在重启…」），让人知道它在自己救，不用手动重开 App。
        val why = if (connected) "" else tsTrouble().ifBlank { text }
        banner.text = (if (why.isNotBlank()) why else getString(R.string.status_lost)) +
            "\n" + getString(R.string.status_tap)
        renderSubtitle()
    }

    /** 隧道没就绪时返回原因（密钥过期 / 拨号失败 / 还没登录），就绪则返回空。 */
    private fun tsTrouble(): String {
        if (!prefs.useEmbeddedTs) return ""
        val s = lastTsStatus ?: return getString(R.string.ts_waiting)
        if (s.ready) return ""
        return tsLabel(s)
    }

    override fun onError(text: String) {
        banner.visibility = View.VISIBLE
        banner.text = getString(R.string.error_body, text)
        banner.setOnClickListener { showServerDialog(force = !prefs.configured) }
    }

    // ------------------------------------------------------------ 顶栏 / 空态

    private fun renderSubtitle() {
        if (!connected) {
            setSubtitle(if (prefs.configured) getString(R.string.status_lost) else getString(R.string.room_sub_offline))
            return
        }
        val total = agents.size + 1
        val online = agents.count { it.status != "offline" } + 1
        // 谁在干活就直说。以前这里永远只报人数，agent 跑起来和卡住看起来一样，
        // 只能靠翻聊天记录猜；多花一行字，省掉「到底动没动」的怀疑。
        val busy = agents.firstOrNull { it.status == "working" }
        if (busy != null) {
            setSubtitle(getString(R.string.room_sub_working, busy.name, total, online))
            subtitle.setTextColor(ContextCompat.getColor(this, R.color.brand))
        } else {
            setSubtitle(getString(R.string.room_sub, total, online))
            subtitle.setTextColor(ContextCompat.getColor(this, R.color.sub))
        }
    }

    private fun setSubtitle(s: String) = subtitle.setText(s)

    private fun syncEmpty() {
        empty.visibility = if (adapter.itemCount == 0) View.VISIBLE else View.GONE
    }

    private fun atBottom(): Boolean {
        if (adapter.itemCount == 0) return true
        return layoutManager.findLastVisibleItemPosition() >= adapter.itemCount - 2
    }

    /** 列表停在最顶上（或者还不够一屏）。决定「加载更早」入口该不该露出来。 */
    private fun atTop(): Boolean {
        if (adapter.itemCount == 0) return true
        return !list.canScrollVertically(-1)
    }

    /**
     * 「加载更早」入口的显隐。
     *
     * 它是浮在列表上的一个小胶囊，一直摆着就会盖住正文——滚到中间时它压在
     * 某条消息上，看着像渲染坏了（12-10 那张截图就是）。所以只在真的在顶部、
     * 且上面还有历史时才露；正在加载时也留着，让人看见它还在转。
     */
    private fun syncOlderPill() {
        olderView.visibility = if (hasOlder && (atTop() || loadingOlder)) {
            View.VISIBLE
        } else {
            View.GONE
        }
    }

    private fun scrollToBottom() {
        if (adapter.itemCount == 0) return
        list.post {
            list.scrollToPosition(adapter.itemCount - 1)
            // 滚到底这一步可能不触发 onScrolled（纯布局定位），所以自己收一次尾，
            // 否则「加载更早」胶囊会停在刚才「在顶部」时算出来的状态上
            syncOlderPill()
        }
    }

    /**
     * 点开正文里的图看大图。
     *
     * 不跳系统浏览器：图已经在这只 ImageView 里了，再走一次网络（地址里还挂着
     * token）既慢，又把带 token 的 URL 留进浏览器历史。直接拿现成的 bitmap
     * 铺满一整层，点一下就退。
     */
    private fun showImage(src: String, iv: ImageView) {
        val d = iv.drawable
        if (d !is BitmapDrawable || d.bitmap == null) {
            toast("图片还没加载出来")
            return
        }
        val full = ImageView(this)
        full.setImageBitmap(d.bitmap)
        full.scaleType = ImageView.ScaleType.FIT_CENTER
        full.setBackgroundColor(0xFF0B0B0F.toInt())
        val dlg = Dialog(this, android.R.style.Theme_Black_NoTitleBar_Fullscreen)
        dlg.setContentView(full)
        full.setOnClickListener { dlg.dismiss() }
        dlg.show()
    }

    /** 图片没取到时只提示一次，别在滑动时反复弹同一个原因。 */
    private val imageFailNoted = HashSet<String>()

    private fun previewImageFallback(src: String, why: String) {
        if (imageFailNoted.add(src)) toast("图片没加载出来：$why")
    }

    /**
     * 打开产物。浏览器拿不了自定义头，所以 token 和设备令牌走 query——
     * 服务端 auth() 两种都认。inline 只给纯文本一类，HTML/SVG 一律下载。
     */
    private fun openArtifact(a: Artifact, inline: Boolean) {
        val enc = { s: String -> java.net.URLEncoder.encode(s, "UTF-8") }
        var url = prefs.baseUrl.trimEnd('/') + "/api/artifacts/" + enc(a.id)
        url += "?token=" + enc(prefs.effectiveToken)
        if (prefs.deviceToken.isNotBlank()) url += "&device_token=" + enc(prefs.deviceToken)
        if (inline) url += "&inline=1"
        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
    }

    /** 加载更早的历史。关键是插完之后把视点放回原来那条消息上。 */
    private fun loadEarlier() {
        if (loadingOlder || oldestId == 0L) return
        loadingOlder = true
        olderView.setText(R.string.loading_older)
        val first = layoutManager.findFirstVisibleItemPosition()
        val offset = if (first >= 0) layoutManager.findViewByPosition(first)?.top ?: 0 else 0
        val beforeCount = adapter.itemCount

        client.fetchEarlier(oldestId, onDone = { msgs, more ->
            adapter.prependOlder(msgs)
            if (msgs.isNotEmpty()) oldestId = msgs.first().id
            hasOlder = more
            loadingOlder = false
            olderView.setText(R.string.load_older)
            syncOlderPill()
            val shift = adapter.itemCount - beforeCount
            if (first >= 0 && shift > 0) {
                list.post { layoutManager.scrollToPositionWithOffset(first + shift, offset) }
            }
            syncEmpty()
        }, onFail = {
            loadingOlder = false
            hasOlder = true          // 失败要留入口重试
            olderView.setText(R.string.older_failed)
            syncOlderPill()
        })
    }

    // ------------------------------------------------------------ 成员面板

    private fun setupPanel() {
        panelTitle.text = getString(R.string.members_title)
    }

    private fun openPanel() {
        if (panelOpen) return
        panelOpen = true
        renderMembers()
        val width = (284 * resources.displayMetrics.density)
        panel.translationX = width
        panel.visibility = View.VISIBLE
        scrim.alpha = 0f
        scrim.visibility = View.VISIBLE
        panel.animate().translationX(0f).setDuration(180).start()
        scrim.animate().alpha(1f).setDuration(180).start()
    }

    private fun closePanel() {
        if (!panelOpen) return
        panelOpen = false
        panel.animate().translationX(panel.width.toFloat()).setDuration(160)
            .withEndAction { panel.visibility = View.GONE }
            .start()
        scrim.animate().alpha(0f).setDuration(160)
            .withEndAction { scrim.visibility = View.GONE }
            .start()
    }

    private fun renderMembers() {
        memberList.removeAllViews()
        panelTitle.text = if (agents.isEmpty()) {
            getString(R.string.members_title)
        } else {
            getString(R.string.room_sub, agents.size + 1, agents.count { it.status != "offline" } + 1)
        }

        addMemberRow(
            name = getString(R.string.members_me),
            detail = prefs.baseUrl,
            state = getString(R.string.status_connected),
            stateColor = R.color.ok,
            avatarColor = ContextCompat.getColor(this, R.color.brand),
        )

        for (a in agents) {
            val (state, color) = when (a.status) {
                "working" -> "执行中" to R.color.brand
                "idle" -> "空闲" to R.color.sub
                "offline" -> getString(R.string.members_offline) to R.color.hint
                else -> "在线" to R.color.ok
            }
            val detail = when {
                a.activity.isNotBlank() -> a.activity
                a.sessionLabel.isNotBlank() -> a.sessionLabel
                else -> getString(R.string.members_no_session)
            }
            addMemberRow(
                name = a.name,
                detail = detail,
                state = state,
                stateColor = color,
                avatarColor = ChatAdapter.colorFor(a.id.ifBlank { a.name }),
            )
        }
    }

    private fun addMemberRow(
        name: String,
        detail: String,
        state: String,
        stateColor: Int,
        avatarColor: Int,
    ) {
        val row = layoutInflater.inflate(R.layout.item_member, memberList, false)
        row.findViewById<TextView>(R.id.avatar).apply {
            text = ChatAdapter.initial(name)
            backgroundTintList = android.content.res.ColorStateList.valueOf(avatarColor)
        }
        row.findViewById<TextView>(R.id.name).text = name
        row.findViewById<TextView>(R.id.detail).text = detail
        row.findViewById<TextView>(R.id.state).apply {
            text = state
            setTextColor(ContextCompat.getColor(this@MainActivity, stateColor))
        }
        memberList.addView(row)
    }

    // ------------------------------------------------------------ 发

    private fun send(raw: String) {
        val text = raw.trim()
        if (text.isEmpty()) return
        if (!prefs.configured) {
            showServerDialog(force = true)
            return
        }

        input.setText("")

        // 先落一个本地气泡：网络慢或者隧道半死的时候，界面至少立刻有反应，
        // 不用等到服务端广播回来才看见自己说的话（以前是「点了没效果」）。
        val localId = -System.nanoTime()
        pending.add(localId to text)
        adapter.append(Msg(localId, System.currentTimeMillis() / 1000.0, "me", "user", text))
        syncEmpty()
        scrollToBottom()

        client.send(text) { err ->
            // 发失败要把话放回输入框，并把占位气泡撤掉。上一版是静默丢掉的，
            // 用户以为发出去了，其实一条都没到。
            pending.firstOrNull { it.second == text }?.let {
                pending.remove(it)
                adapter.remove(it.first)
                syncEmpty()
            }
            if (input.text.isNullOrBlank()) {
                input.setText(text)
                input.setSelection(input.text.length)
            }
            toast(getString(R.string.send_failed, err))
        }
    }

    private fun copyMessage(m: Msg) {
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        cm.setPrimaryClip(ClipData.newPlainText("agentroom", m.content))
        toast(getString(R.string.copy_msg))
    }

    /**
     * 长按一条消息：复制，或者看这一轮 agent 改了哪些文件（t3code 的 checkpoint）。
     * 没有 task_id / 没快照的消息不显示第二项，免得点了没反应。
     */
    private fun messageActions(m: Msg) {
        // 用「文案 -> 动作」配对，而不是按下标猜：选项会随消息类型增减，
        // 按下标 if/else 迟早错位（加一项就得改三个地方）。
        val acts = mutableListOf<Pair<String, () -> Unit>>()
        acts += getString(R.string.copy_msg) to { copyMessage(m) }
        if (m.taskId.isNotBlank() && !m.mine) {
            acts += "看这一轮改了什么" to { showCheckpoint(m.taskId) }
        }
        // 只有自己发的指令、以及系统提示才给撤回。agent 回复上的 taskId 指的是
        // 「产生这条回复的那个任务」，早就跑完了，点了只会得到一句「已经结束」。
        if (m.taskId.isNotBlank() && (m.mine || m.kind == "system")) {
            acts += "撤回这条任务" to { confirmCancel(m) }
        }
        AlertDialog.Builder(this)
            .setTitle(m.sender.ifBlank { "消息" })
            .setItems(acts.map { it.first }.toTypedArray()) { _, which -> acts[which].second() }
            .show()
    }

    /**
     * 撤回排队中的任务。
     *
     * 先问一句，是因为它删的是「你刚发出的那条指令」，误触代价比复制大。
     * 已经开跑的那条服务端会拒绝，并把原因带回来——那句「已经在跑了，撤不回来」
     * 原样弹出，比「操作失败」有用。
     */
    private fun confirmCancel(m: Msg) {
        AlertDialog.Builder(this)
            .setTitle("撤回这条任务？")
            .setMessage("撤回后它不会再被执行。已经在跑的那条撤不回来，会当场告诉你。")
            .setNegativeButton("算了", null)
            .setPositiveButton("撤回") { _, _ ->
                client.cancelTask(m.taskId) { err, msg ->
                    if (err != null) toast(err) else toast(msg ?: "已撤回")
                }
            }
            .show()
    }

    private fun showCheckpoint(taskId: String) {
        client.checkpoint(taskId) { data, err ->
            if (err != null) {
                toast("查改动失败：$err")
                return@checkpoint
            }
            if (data == null || !data.optBoolean("available")) {
                toast("这条任务没有文件快照（工作目录不是 git 仓库）")
                return@checkpoint
            }
            val files = data.optJSONArray("files")
            val lines = StringBuilder("这一轮改了什么（${taskId.take(16)}）\n\n")
            if (files == null || files.length() == 0) {
                lines.append("没有文件改动\n")
            } else {
                for (i in 0 until files.length()) {
                    val f = files.optJSONObject(i) ?: continue
                    lines.append("${f.optString("path")}  +${f.optString("add")} -${f.optString("del")}\n")
                }
            }
            lines.append("\n${data.optString("diff").take(3000)}")

            AlertDialog.Builder(this)
                .setTitle("这一轮改了什么")
                .setMessage(lines.toString())
                .setPositiveButton("回滚到任务开始前") { _, _ ->
                    AlertDialog.Builder(this)
                        .setTitle("确认回滚？")
                        .setMessage("会覆盖这一轮改过的文件，并删掉期间新增的文件。这一步不能撤销。")
                        .setNegativeButton("取消", null)
                        .setPositiveButton("确认回滚") { _, _ ->
                            client.rollback(taskId) { e, msg ->
                                if (e != null) toast("回滚失败：$e") else toast(msg ?: "已回滚")
                            }
                        }
                        .show()
                }
                .setNegativeButton("关闭", null)
                .show()
        }
    }

    // ------------------------------------------------------------ 设置

    private fun showServerDialog(force: Boolean) {
        val view = layoutInflater.inflate(R.layout.dialog_server, null)
        val url = view.findViewById<EditText>(R.id.inputUrl)
        val advancedToggle = view.findViewById<TextView>(R.id.advancedToggle)
        val advancedGroup = view.findViewById<View>(R.id.advancedGroup)
        val cbKeepAlive = view.findViewById<android.widget.CheckBox>(R.id.cbKeepAlive)
        val help = view.findViewById<TextView>(R.id.helpText)
        val tsStatusView = view.findViewById<TextView>(R.id.tsStatus)
        val btnPrimary = view.findViewById<android.widget.Button>(R.id.btnPrimary)
        val btnDiscover = view.findViewById<android.widget.Button>(R.id.btnDiscover)
        val discoverStatus = view.findViewById<TextView>(R.id.discoverStatus)
        val emailInput = view.findViewById<EditText>(R.id.inputServerEmail)
        val tokenInput = view.findViewById<EditText>(R.id.inputToken)
        val btnUpdate = view.findViewById<android.widget.Button>(R.id.btnUpdate)
        val btnDiag = view.findViewById<android.widget.Button>(R.id.btnDiag)
        // 主按钮要能触发「保存并连接」，而对话框是后面才建出来的，先留个引用
        var dlgRef: AlertDialog? = null

        url.setText(prefs.baseUrl)
        cbKeepAlive.isChecked = prefs.keepAlive
        // 勾上就当场要权限：等到任务跑完才要，那会儿人早就不在设置页了
        cbKeepAlive.setOnCheckedChangeListener { _, checked -> if (checked) askNotificationPermission() }
        emailInput.setText(prefs.expectedServerEmail)
        tokenInput.setText(prefs.token)
        help.setTextIsSelectable(true)   // 崩溃日志要能选中复制
        help.text = getString(R.string.discover_hint)

        // 节点没起来就把 Go 侧日志的最后一段直接铺在这里。
        // 之前只有一句「崩溃了」，什么原因都看不到——日志在 App 私有目录，
        // 没 root 翻不到，只能等下次盲改。这一段就是给人截图/复制的。
        // 现在只要「没连上」就显示，不只崩溃：登录卡住时，日志里写着卡在哪一步。
        fun refreshDiag() {
            runCatching { ensureEmbeddedTs() }.getOrNull()?.let { ts ->
                val st = runCatching { ts.status() }.getOrNull()
                val tail = ts.logTail()
                if (tail.isNotBlank() && (ts.crashedLastRun || st == null || !st.ready)) {
                    help.text = getString(R.string.ts_diag_head) + "\n" + tail
                }
            }
        }
        refreshDiag()

        // 这行以前一直是 gone，代码只改文字不显示，用户只看到一闪而过的 toast。
        // 显式打开，并在点「发现」时按实时状态刷新。
        tsStatusView.visibility = View.VISIBLE
        tsStatusView.text = tsLabel(runCatching { ensureEmbeddedTs().status() }.getOrNull() ?: lastTsStatus)
        discoverStatus.visibility = View.GONE

        // 整个页面只有这一个按钮。它的文案就是「下一步该做什么」：
        // 没登录→登录，登录了没地址→找电脑，有地址→连接。
        // 用户不用判断自己现在处于哪一步。
        fun syncPrimary(s: EmbeddedTailscale.Status?) {
            val ready = s != null && s.ready && s.proxyPort > 0
            val hasUrl = !url.text.isNullOrBlank() || prefs.baseUrl.isNotBlank()
            // 老配置是口令直连、没开内嵌 Tailscale：这种人不需要登录，别给他一个
            // 「登录 Tailscale」的按钮，直接给「连接」。
            val direct = !prefs.useEmbeddedTs && prefs.baseUrl.isNotBlank()
            btnPrimary.text = when {
                direct || (ready && hasUrl) -> getString(R.string.btn_connect)
                ready -> getString(R.string.btn_find_server)
                s?.state == "Starting" -> getString(R.string.status_connecting)
                else -> getString(R.string.btn_login_ts)
            }
            btnPrimary.isEnabled = s?.state != "Starting"
        }
        syncPrimary(runCatching { ensureEmbeddedTs().status() }.getOrNull() ?: lastTsStatus)

        fun say(msg: String, warn: Boolean = false) {
            discoverStatus.visibility = View.VISIBLE
            discoverStatus.text = msg
            discoverStatus.setTextColor(getColor(if (warn) R.color.warn_ink else R.color.sub))
        }

        // 点了「发现服务端」但节点还没起来时，等它就绪后自动接着发现一次
        var pendingAutoDiscover = false

        fun runDiscovery(fromClick: Boolean) {
            val ts = ensureEmbeddedTs()
            // 用实时状态，别用缓存的 lastTsStatus：设置页可能开着放了很久
            val st = ts.status()
            tsStatusView.visibility = View.VISIBLE
            tsStatusView.text = tsLabel(st)
            refreshDiag()

            // 邮箱不用手填。服务端和这台手机在同一个 tailnet、同一个账号，
            // 浏览器里登录时账号就已经确定了，直接用本机登录邮箱即可。
            var email = emailInput.text.toString().trim().lowercase()
            if (email.isBlank()) email = st.loginName.trim().lowercase()
            if (email.isBlank()) {
                if (fromClick) {
                    toast(getString(R.string.ts_need_email))
                    say(getString(R.string.ts_need_email), true)
                }
                return
            }
            // 回填到输入框：用户看得见到底用的是哪个账号
            if (emailInput.text.isNullOrBlank()) emailInput.setText(email)
            prefs.expectedServerEmail = email

            // 先判「连上了没有」。以前先判 auth_url，而 ipnlocal 登录完成后
            // 不一定清掉它 —— 节点明明已经 Running，界面却永远停在「还没登录」，
            // 点「发现服务端」也被挡回去。2.6.6 装完登录成功却卡住就是这个。
            if (!(st.ready && ts.proxyPort > 0)) {
                if (st.state == "NeedsLogin" || st.authUrl.isNotBlank()) {
                    say(getString(R.string.discover_need_login), true)
                    if (fromClick) ts.login()
                    return
                }
                // 节点压根没起来（not-started）或启动报错：重试启动，起来后自动接着发现。
                // 以前这里只说一句「正在连接」，节点要是没起来就永远停在那。
                if (st.state == "not-started" || st.state == "error") {
                    pendingAutoDiscover = true
                    ts.start(manual = true)
                    say(getString(R.string.discover_starting_ts), true)
                } else {
                    say(getString(R.string.discover_connecting, st.state.ifBlank { "启动中" }), true)
                }
                return
            }

            btnDiscover.isEnabled = false
            say(getString(R.string.discover_running))

            // 三种失败要分开说：没接口 / 读失败 / 真的没设备。
            // 以前全被吞成空列表，一律显示「桥接库不支持」，把真实原因盖掉了。
            val res = ts.peersResult()
            if (!res.supported) {
                btnDiscover.isEnabled = true
                say(getString(R.string.discover_old_aar), true)
                return
            }
            if (!res.ok) {
                btnDiscover.isEnabled = true
                val why = res.error.ifBlank { st.error.ifBlank { "未知错误" } }
                say(getString(R.string.discover_status_failed, why), true)
                return
            }
            if (res.peers.isEmpty()) {
                btnDiscover.isEnabled = true
                say(getString(R.string.discover_no_devices), true)
                return
            }
            val names = res.peers.map {
                it.loginName.ifBlank { it.dnsName.ifBlank { "未命名设备" } }
            }.distinct()
            if (names.none { it.equals(email, ignoreCase = true) }) {
                btnDiscover.isEnabled = true
                say(getString(R.string.discover_email_miss, names.joinToString("、")), true)
                return
            }

            ServerDiscovery(ts.proxyPort).discover(res.peers, email) { found, err ->
                btnDiscover.isEnabled = true
                if (found != null) {
                    url.setText(found)
                    syncPrimary(st)   // 地址有了，主按钮该变成「连接」
                    say(getString(R.string.discover_ok, found))
                    toast(getString(R.string.discover_ok, found))
                } else {
                    val msg = if (err == "no_response") {
                        getString(R.string.discover_failed)
                    } else {
                        getString(R.string.discover_no_peers)
                    }
                    say(msg, true)
                }
            }
        }

        // 地址、口令、诊断全部收进「高级设置」。
        // 默认界面上只留状态和主按钮，不再让人对着一屏输入框发呆。
        advancedToggle.setOnClickListener {
            val show = advancedGroup.visibility != View.VISIBLE
            advancedGroup.visibility = if (show) View.VISIBLE else View.GONE
        }

        fun saveAndConnect(): Boolean {
            val u = ServerConfig.normalize(url.text.toString())
            if (u.isEmpty()) {
                url.error = getString(R.string.err_url_empty)
                advancedGroup.visibility = View.VISIBLE   // 报错得让人看得见
                return false
            }
            val email = emailInput.text.toString().trim().lowercase()
            val embedded = prefs.useEmbeddedTs || email.isNotBlank()
            val newToken = tokenInput.text.toString().trim()
            val changed = u != prefs.baseUrl || embedded != prefs.useEmbeddedTs || newToken != prefs.token
            // 填了邮箱就走内嵌 Tailscale（自动发现）；老口令配置没邮箱，
            // 保留直连，免得现有用户升级后连不上（高级区给他们留了地址栏）。
            prefs.useEmbeddedTs = embedded
            prefs.useTailscale = false
            if (email.isNotBlank()) prefs.expectedServerEmail = email
            prefs.baseUrl = u
            // 口令以前没有任何入口能写，服务端又是默认 token 模式：手机只能靠
            // tailnet 身份，一旦身份解析不出来就 401，用户还找不到地方补。
            prefs.token = newToken
            prefs.keepAlive = cbKeepAlive.isChecked
            if (cbKeepAlive.isChecked) KeepAliveService.start(this) else KeepAliveService.stop(this)
            if (embedded) ensureEmbeddedTs() else {
                appliedProxyPort = 0
                embeddedTs?.stop()
                embeddedTs = null
            }
            dlgRef?.dismiss()
            if (changed || !bootstrapped) connect() else client.start()
            return true
        }

        btnPrimary.setOnClickListener {
            val ts = ensureEmbeddedTs()
            val st = runCatching { ts.status() }.getOrNull()
            // 口令直连的老配置没有「登录」这一步，主按钮就是「连接」
            if (!prefs.useEmbeddedTs && prefs.baseUrl.isNotBlank()) {
                saveAndConnect()
                return@setOnClickListener
            }
            when {
                // 没登录 / 还没起来：同一个入口，login 内部会确保先 start
                st == null || !st.ready -> ts.login()
                url.text.isNullOrBlank() && prefs.baseUrl.isBlank() -> runDiscovery(true)
                else -> saveAndConnect()
            }
        }

        btnUpdate.setOnClickListener {
            btnUpdate.isEnabled = false
            UpdateChecker(this).check(showUpToDate = true) { msg ->
                btnUpdate.isEnabled = true
                toast(msg)
            }
        }
        btnDiscover.setOnClickListener { runDiscovery(true) }

        // 手机上看不到 logcat，日志在 app 私有目录也翻不到。一键复制整段，
        // 用户粘过来就能定位——不用再靠截图猜。
        btnDiag.setOnClickListener {
            val ts = ensureEmbeddedTs()
            val st = ts.status()
            val ver = runCatching {
                packageManager.getPackageInfo(packageName, 0).versionName
            }.getOrDefault("?")
            val sb = StringBuilder()
            sb.append("AgentRoom ").append(ver).append('\n')
            sb.append("ws=").append(if (client.connected) "up" else "down").append('\n')
            sb.append("state=").append(st.state)
            sb.append("  ready=").append(st.ready)
            sb.append("  expired=").append(st.expired)
            sb.append("  proxy=").append(st.proxyPort).append('\n')
            sb.append("ips=").append(st.ips.joinToString(","))
            sb.append("  dns=").append(st.dnsName)
            sb.append("  login=").append(st.loginName).append('\n')
            sb.append("baseUrl=").append(prefs.baseUrl).append('\n')
            if (st.error.isNotBlank()) sb.append("error=").append(st.error).append('\n')
            if (st.dialError.isNotBlank()) sb.append("dial_error=").append(st.dialError).append('\n')
            if (st.authUrl.isNotBlank()) sb.append("auth_url=").append(st.authUrl).append('\n')
            sb.append("--- bridge.log ---\n").append(ts.logTail(6000))
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
            cm.setPrimaryClip(android.content.ClipData.newPlainText("AgentRoom diag", sb.toString()))
            toast(getString(R.string.ts_diag_copied))
        }

        // 自动恢复的最后一道兜底。链路判死会自己重启隧道（见 RoomClient.restartLink），
        // 但 Go 侧偶而会卡在某个状态里起不来：这时候只能手动来一下，
        // 总不能让用户卸载重装来"重启一下试试"。
        val btnRestartTs = view.findViewById<android.widget.Button>(R.id.btnRestartTs)
        btnRestartTs.setOnClickListener {
            runCatching { ensureEmbeddedTs().restart("用户手动重启") }
            toast(getString(R.string.ts_restarting))
            // 隧道起来后不需要用户再点「连接」：4 秒后强制重握手一次
            ui.postDelayed({ client.reconnectNow() }, 4_000)
        }
        // 打开设置页就试一次：还没填过地址时自动找，省得用户对着按钮猜。
        // 邮箱不用有值——登录邮箱会在 runDiscovery 里自动取。
        if (prefs.baseUrl.isBlank()) {
            view.post { runDiscovery(false) }
        }
        // 配对码已下线：同 tailnet 的设备凭 Tailscale 身份直接连，服务端不再
        // 发码也不再看设备令牌（2026-12-03，码从来没被核销过，纯属多一项要填）。

        var autoDiscovered = false
        var lastDiagAt = 0L
        onTsStatus = { s ->
            tsStatusView.text = tsLabel(s)
            syncPrimary(s)
            // 登录完 tailnet 把账号邮箱告诉我们了，直接回填，省得用户再去问自己邮箱
            if (emailInput.text.isNullOrBlank() && s.loginName.isNotBlank()) {
                emailInput.setText(s.loginName)
            }
            // 没连上时把日志刷新一下（限流，别每秒读文件）
            if (!s.ready && System.currentTimeMillis() - lastDiagAt > 5000) {
                lastDiagAt = System.currentTimeMillis()
                refreshDiag()
            }
            // 刚才点「发现」时节点还没起来，或者节点刚变 ready 而地址还空着：
            // 自动接着发现一次，不用再点。
            if (s.ready && (pendingAutoDiscover || (!autoDiscovered && url.text.isNullOrBlank()))) {
                pendingAutoDiscover = false
                autoDiscovered = true
                view.post { runDiscovery(false) }
            }
        }

        val builder = AlertDialog.Builder(this)
            .setTitle(R.string.settings_title)
            .setView(view)
            .setPositiveButton(R.string.save, null)
        if (!force) builder.setNegativeButton(R.string.cancel, null)

        val dlg = builder.create()
        dlgRef = dlg
        dlg.setCancelable(!force)
        dlg.setOnDismissListener { onTsStatus = null }
        // 自己接管「保存」：地址不合法时不能让对话框关掉
        dlg.setOnShowListener {
            dlg.getButton(android.content.DialogInterface.BUTTON_POSITIVE).setOnClickListener {
                saveAndConnect()
            }
        }
        dlg.show()
    }

    // ------------------------------------------------------------ 杂项

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_SHORT).show()

    private fun showKeyboard() {
        val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
        imm.showSoftInput(input, InputMethodManager.SHOW_IMPLICIT)
    }

    private fun hideKeyboard() {
        val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
        imm.hideSoftInputFromWindow(input.windowToken, 0)
    }
}
