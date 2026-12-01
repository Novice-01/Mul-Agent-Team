package com.agentroom.app

import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.Menu
import android.view.MenuItem
import android.view.View
import android.webkit.CookieManager
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.widget.Toolbar
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout
import com.google.android.material.textfield.TextInputEditText

/**
 * 主界面：一个 WebView 装着服务端下发的手机端页面。
 *
 * 为什么用 WebView 而不是重写一套原生界面：服务端本来就是「页面 + WebSocket」，
 * 手机端那套 QQ 群聊样式（气泡、@、成员面板、流式输出）已经在浏览器里验证过。
 * 原生壳要解决的问题只有三个：记住地址和口令、局域网 http、返回键和下拉刷新。
 * 重写界面等于把同一份交互维护两遍，而且两边一定会有细节对不上。
 */
class MainActivity : AppCompatActivity() {

    private lateinit var web: WebView
    private lateinit var refresh: SwipeRefreshLayout
    private lateinit var errorView: TextView
    private lateinit var cfg: ServerConfig

    private var fileCallback: ValueCallback<Array<Uri>>? = null

    private val pickFiles = registerForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        fileCallback?.onReceiveValue(if (uris.isEmpty()) null else uris.toTypedArray())
        fileCallback = null
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        setSupportActionBar(findViewById<Toolbar>(R.id.toolbar))
        cfg = ServerConfig(this)

        web = findViewById(R.id.web)
        refresh = findViewById(R.id.refresh)
        errorView = findViewById(R.id.error)

        setupWebView()
        refresh.setOnRefreshListener { web.reload() }
        setupBackHandling()

        when {
            savedInstanceState != null -> web.restoreState(savedInstanceState)
            cfg.configured -> load()
            else -> askServer(firstRun = true)
        }
    }

    // ------------------------------------------------------------ WebView
    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        CookieManager.getInstance().setAcceptCookie(true)

        web.settings.apply {
            javaScriptEnabled = true
            // 页面用 localStorage 记住口令，关掉这个每次都要重输
            domStorageEnabled = true
            databaseEnabled = true
            useWideViewPort = true
            loadWithOverviewMode = true
            mediaPlaybackRequiresUserGesture = false
            // 服务端是 http://192.168.x.x:8090，页面里也可能混着 http 资源
            mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            userAgentString = userAgentString + " AgentRoomApp/1.1"
        }
        web.setBackgroundColor(0xFFF2F3F5.toInt())

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val url = request.url
                val scheme = url.scheme.orEmpty()
                val sameSite = (scheme == "http" || scheme == "https") && url.host == cfg.host
                if (sameSite) return false
                // 外链、mailto、tel 交给系统，别在聊天窗口里出不来
                return runCatching {
                    startActivity(Intent(Intent.ACTION_VIEW, url))
                    true
                }.getOrDefault(false)
            }

            override fun onPageFinished(view: WebView, url: String) {
                refresh.isRefreshing = false
                errorView.visibility = View.GONE
            }

            override fun onReceivedError(
                view: WebView,
                request: WebResourceRequest,
                error: WebResourceError
            ) {
                if (!request.isForMainFrame) return
                refresh.isRefreshing = false
                showError(error.description?.toString().orEmpty())
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView,
                callback: ValueCallback<Array<Uri>>,
                params: FileChooserParams
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                return runCatching {
                    pickFiles.launch("*/*")
                    true
                }.getOrDefault(false)
            }
        }
    }

    private fun load() {
        errorView.visibility = View.GONE
        refresh.isRefreshing = true
        web.loadUrl(cfg.pageUrl())
    }

    private fun showError(detail: String) {
        val body = getString(
            R.string.error_body,
            cfg.baseUrl,
            detail.ifBlank { getString(R.string.error_unknown) }
        )
        errorView.text = body
        errorView.visibility = View.VISIBLE
    }

    // ------------------------------------------------------------ 返回键
    private fun setupBackHandling() {
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) {
                    web.goBack()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })
    }

    // ------------------------------------------------------------ 菜单
    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menuInflater.inflate(R.menu.main_menu, menu)
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean = when (item.itemId) {
        R.id.action_refresh -> {
            web.reload(); true
        }
        R.id.action_settings -> {
            askServer(); true
        }
        R.id.action_copy -> {
            copyAddress(); true
        }
        else -> super.onOptionsItemSelected(item)
    }

    private fun copyAddress() {
        val cm = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
        cm.setPrimaryClip(ClipData.newPlainText("Agent Room", cfg.pageUrl()))
        Toast.makeText(this, R.string.copied, Toast.LENGTH_SHORT).show()
    }

    // ------------------------------------------------------------ 设置
    private fun askServer(firstRun: Boolean = false) {
        val view = layoutInflater.inflate(R.layout.dialog_server, null)
        val inputUrl = view.findViewById<TextInputEditText>(R.id.inputUrl)
        val inputToken = view.findViewById<TextInputEditText>(R.id.inputToken)
        inputUrl.setText(cfg.baseUrl)
        inputToken.setText(cfg.token)

        val dialog = AlertDialog.Builder(this)
            .setTitle(if (firstRun) R.string.setup_title else R.string.settings_title)
            .setView(view)
            .setPositiveButton(R.string.save, null)
            .setNegativeButton(R.string.cancel, null)
            .create()

        dialog.setCancelable(!firstRun)
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val url = ServerConfig.normalize(inputUrl.text?.toString().orEmpty())
                if (url.isEmpty()) {
                    Toast.makeText(this, R.string.err_url_empty, Toast.LENGTH_SHORT).show()
                    return@setOnClickListener
                }
                cfg.save(url, inputToken.text?.toString().orEmpty())
                dialog.dismiss()
                load()
            }
        }
        dialog.show()
    }

    // ------------------------------------------------------------ 生命周期
    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    override fun onResume() {
        super.onResume()
        web.onResume()
        WebView.resumeTimers()   // 静态方法，别写成 web.resumeTimers()
    }

    override fun onPause() {
        web.onPause()
        WebView.pauseTimers()
        super.onPause()
    }

    override fun onDestroy() {
        web.destroy()
        super.onDestroy()
    }
}
