// Package tsnetbridge  App  Tailscale
//
// gomobile bind  JSON
//
//	127.0.0.1  HTTP OkHttp
//	tsnet  netstack  tailnet
//	VPN  Android  VPN
package tsnetbridge

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"runtime/debug"
	"strings"
	"sync"
	"time"

	// 这一行是 Android 能跑起来的关键，别删。
	//
	// Android SDK 30 起禁止 app UID 开 NETLINK_ROUTE，Go 的 net.Interfaces()
	// 必定失败，netmon 起不来，tsnet.Start() 直接返回错误。tailscale 官方为此
	// 留了 feature/androidbin：网卡列表拿不到时，用「拨一个 UDP socket 让内核
	// 挑出口地址」的办法造一个合成网卡（不发包，app 有权限），magicsock 拿到
	// 本机出口 IP 就够打洞了。它同时带进 androiddns（Android 没有
	// /etc/resolv.conf）和系统证书库，否则连 controlplane 的 TLS 都过不去。
	_ "tailscale.com/feature/androidbin"

	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tsnet"
)

// Snapshot  Kotlin
type Snapshot struct {
	State       string   `json:"state"`
	AuthURL     string   `json:"auth_url"`
	IPs         []string `json:"ips"`
	DNSName     string   `json:"dns_name"`
	LoginName   string   `json:"login_name"`
	Tailnet     string   `json:"tailnet"`
	HaveNodeKey bool     `json:"have_node_key"`
	Expired     bool     `json:"expired"`
	ProxyPort   int      `json:"proxy_port"`
	Ready       bool     `json:"ready"`
	Error       string   `json:"error,omitempty"`
	// DialError 是最近一次宿主网络拨号失败的原因（到控制平面 / DERP）。
	// 界面在「等待认证」时可以把它显示出来：卡在登录十有八九是网络，
	// 不是用户没点授权。
	DialError string `json:"dial_error,omitempty"`
}

// Bridge  tsnet  HTTP
type Bridge struct {
	mu       sync.Mutex
	dir      string
	hostname string
	control  string
	server   *tsnet.Server
	listener net.Listener
	port     int

	logMu       sync.Mutex
	logFile     *os.File
	logBuf      []string
	err         string
	starting    bool   // s.Start() 正在跑：这段时间 server 还是 nil，但状态得报「启动中」
	lastDialErr string // 上一次拨号失败的文本，用来给日志去重
	dialErr     string // 最近一次拨号失败，给界面看
}

// New dir  App Android  filesDir/tsnet
func New(dir, controlURL, hostname string) *Bridge {
	b := &Bridge{dir: dir, control: controlURL, hostname: hostname}
	b.openLog()
	return b
}

// Start
//
//	StatusJSON  state / auth_url
func (b *Bridge) Start() (err error) {
	// Go 的 panic 一旦飞出 JNI 边界就没法收：gomobile 生成的包装里没有 recover，
	// 运行时直接 abort 整个进程（Android 上就是「打开就闪退」+ libgojni.so 的
	// runtime.raise）。Kotlin 的 try/catch 拦不住它，只能在这里兜。
	defer func() {
		if r := recover(); r != nil {
			err = b.recoverPanic("tsnet.Start", r)
		}
	}()
	b.mu.Lock()
	if b.server != nil {
		b.mu.Unlock()
		return nil
	}
	if b.starting {
		b.mu.Unlock()
		return errors.New("tsnet 正在启动")
	}
	b.starting = true
	b.err = ""
	b.mu.Unlock()
	b.logf("Start: begin dir=%s hostname=%s", b.dir, b.hostname)
	b.setupEnv()

	// 失败统一收口：复位 starting，把原因留给 StatusJSON 显示
	fail := func(err error) error {
		b.mu.Lock()
		b.starting = false
		b.err = err.Error()
		b.mu.Unlock()
		return err
	}

	s := &tsnet.Server{
		Dir:        b.dir,
		Hostname:   b.hostname,
		ControlURL: b.control,
		Logf:       b.logf,
		UserLogf:   b.logf,
		// SystemDial 必须显式给。不设的话 tsnet 会拿 netmon 去构造
		// netns.Dialer，而 Android 上 netmon 是被降级成静态快照的（没有接口
		// 信息），构造出来的 dialer 会让所有 host 网络连接失败——连 control
		// server 和 DERP 都连不上，节点照样起不来。这里直接用系统 dialer。
		//
		// 控制平面（controlplane.tailscale.com）的连接也走这个 dialer，
		// 所以「只拨 IPv4」这件事必须落在这里，见 dialHost 的注释。
		// 失败要落日志：下次再卡在「等待认证」，看最后几行就知道是哪一步断的。
		SystemDial: func(ctx context.Context, network, address string) (net.Conn, error) {
			c, err := b.dialHost(ctx, network, address)
			if err != nil {
				b.logDialFail(network, address, err)
			} else {
				b.clearDialErr()
			}
			return c, err
		},
	}
	// 关键：s.Start() 会做网络和磁盘初始化，可能耗时数秒甚至卡住。
	// 以前这里全程持着 b.mu，而 Kotlin 每秒都调 StatusJSON/ProxyPort，
	// 一旦它卡住，主线程就等锁冻死——表现就是「点按钮毫无反应」。
	b.logf("Start: tsnet.Start() begin")
	if err := s.Start(); err != nil {
		b.logf("Start: tsnet.Start() failed: %v", err)
		return fail(err)
	}
	b.logf("Start: tsnet.Start() ok, 本地代理准备监听")

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		_ = s.Close()
		return fail(err)
	}

	b.mu.Lock()
	b.server = s
	b.listener = ln
	b.port = ln.Addr().(*net.TCPAddr).Port
	b.starting = false
	b.err = ""
	b.mu.Unlock()
	go b.serve(ln)
	b.logf("Start: ready, proxy=127.0.0.1:%d", ln.Addr().(*net.TCPAddr).Port)
	return nil
}

// ProxyPort 0
func (b *Bridge) ProxyPort() int {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.port
}

// StartLogin  URL
func (b *Bridge) StartLogin() (err error) {
	defer func() {
		if r := recover(); r != nil {
			err = b.recoverPanic("StartLogin", r)
		}
	}()
	b.mu.Lock()
	s := b.server
	b.mu.Unlock()
	if s == nil {
		return errors.New("bridge not started")
	}
	client, err := s.LocalClient()
	if err != nil {
		return err
	}
	return client.StartLoginInteractive(context.Background())
}

// Logout
func (b *Bridge) Logout() (err error) {
	defer func() {
		if r := recover(); r != nil {
			err = b.recoverPanic("Logout", r)
		}
	}()
	b.mu.Lock()
	s := b.server
	b.mu.Unlock()
	if s == nil {
		return nil
	}
	client, err := s.LocalClient()
	if err != nil {
		return err
	}
	return client.Logout(context.Background())
}

// StatusJSON Kotlin  1  auth_url
func (b *Bridge) StatusJSON() (out string) {
	// 它每秒都被 Kotlin 调一次，panic 就是必闪退，必须兜住
	defer func() {
		if r := recover(); r != nil {
			_ = b.logPanic("StatusJSON", r)
			out = encode(Snapshot{State: "error", Error: fmt.Sprintf("status panic: %v", r)})
		}
	}()
	b.mu.Lock()
	s, port, lastErr, starting := b.server, b.port, b.err, b.starting
	b.mu.Unlock()
	b.logMu.Lock()
	dialErr := b.dialErr
	b.logMu.Unlock()

	snap := Snapshot{ProxyPort: port, Error: lastErr, DialError: dialErr}
	if s == nil {
		// 正在 s.Start() 里：报 Starting，让界面显示「启动中」而不是 not-started
		if starting {
			snap.State = "Starting"
		} else {
			snap.State = "not-started"
		}
		return encode(snap)
	}

	client, err := s.LocalClient()
	if err != nil {
		snap.Error = err.Error()
		snap.State = "error"
		return encode(snap)
	}
	st, err := client.StatusWithoutPeers(context.Background())
	if err != nil {
		snap.Error = err.Error()
		snap.State = "error"
		return encode(snap)
	}

	snap.State = st.BackendState
	snap.AuthURL = st.AuthURL
	snap.HaveNodeKey = st.HaveNodeKey
	snap.IPs = make([]string, 0, len(st.TailscaleIPs))
	for _, ip := range st.TailscaleIPs {
		snap.IPs = append(snap.IPs, ip.String())
	}
	if st.CurrentTailnet != nil {
		snap.Tailnet = st.CurrentTailnet.Name
	}
	if self := st.Self; self != nil {
		snap.DNSName = self.DNSName
		snap.Expired = self.Expired
		if self.KeyExpiry != nil && !self.KeyExpiry.IsZero() && self.KeyExpiry.Before(time.Now()) {
			snap.Expired = true
		}
		if u, ok := st.User[self.UserID]; ok {
			snap.LoginName = u.LoginName
		}
	}
	snap.Ready = st.BackendState == ipn.Running.String() && !snap.Expired && port != 0

	// 已经连上了就把 auth_url 抹掉。
	//
	// ipnlocal 在需要登录时把 AuthURL 记在状态里，登录完成后并不一定立刻清。
	// 结果就是：浏览器里早就显示 Login successful、节点也已经 Running，App 还
	// 捏着上一轮的 auth_url，界面按「有 auth_url = 还没登录」判，于是永远停在
	// 「在浏览器里完成认证」，点「发现服务端」也被挡回去——2.6.6 上就是这个现象。
	// 状态是 Running 就说明不需要认证了，这个字段没有意义。
	if st.BackendState == ipn.Running.String() {
		snap.AuthURL = ""
	}
	return encode(snap)
}

func encode(s Snapshot) string {
	b, _ := json.Marshal(s)
	return string(b)
}

// openLog 打开 <filesDir>/tsnet/bridge.log。
//
// 为什么要有这个文件：tsnet 会在自己起的 goroutine 里干活，那些 goroutine 一旦
// panic，recover 在哪都兜不住，进程必定被 abort。这时唯一能留下的证据就是日志
// 文件里最后几行——它告诉我们走到哪一步、报了什么。
func (b *Bridge) openLog() {
	if b.dir == "" {
		return
	}
	if err := os.MkdirAll(b.dir, 0o700); err != nil {
		return
	}
	path := filepath.Join(b.dir, "bridge.log")
	if fi, err := os.Stat(path); err == nil && fi.Size() > 256<<10 {
		_ = os.Rename(path, filepath.Join(b.dir, "bridge.prev.log"))
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return
	}
	b.logFile = f
}

// logf 同时写内存环形缓冲和日志文件，签名与 tsnet.Server.Logf 一致。
func (b *Bridge) logf(format string, a ...any) {
	line := time.Now().Format("15:04:05.000") + " " + fmt.Sprintf(format, a...)
	b.logMu.Lock()
	b.logBuf = append(b.logBuf, line)
	if n := len(b.logBuf); n > 300 {
		b.logBuf = b.logBuf[n-300:]
	}
	f := b.logFile
	b.logMu.Unlock()
	if f != nil {
		_, _ = f.WriteString(line + "\n")
	}
}

// logBufCopy 是崩溃时能塞进错误信息里的最后几行。
func (b *Bridge) logBufCopy() string {
	b.logMu.Lock()
	defer b.logMu.Unlock()
	s := strings.Join(b.logBuf, "\n")
	if len(s) > 1500 {
		s = s[len(s)-1500:]
	}
	return s
}

func (b *Bridge) logPanic(where string, r any) error {
	err := fmt.Errorf("%s panic: %v", where, r)
	b.logf("[panic] %v\n%s", err, debug.Stack())
	return err
}

// recoverPanic 把 Go 的 panic 变成普通错误，并把原因留在 StatusJSON 里。
func (b *Bridge) recoverPanic(where string, r any) error {
	err := b.logPanic(where, r)
	b.mu.Lock()
	b.starting = false
	b.err = err.Error()
	b.mu.Unlock()
	return err
}

// setupEnv 把 HOME / TMPDIR / XDG_* 指到 App 私有目录。
//
// Android 进程没有 HOME，也没有 /tmp。tailscale 里 logpolicy 找「安全
// 目录」存日志状态时会按 systemd → 守护进程目录 → 用户缓存目录 → 当前目录
// → 临时目录 的顺序回退，在 Android 上每一环都落空，最后 panic
// （no safe place to store log state）——又是一个能把进程带走的坑。
func (b *Bridge) setupEnv() {
	if b.dir == "" {
		return
	}
	cache := filepath.Join(b.dir, "cache")
	config := filepath.Join(b.dir, "config")
	for _, d := range []string{b.dir, cache, config} {
		_ = os.MkdirAll(d, 0o700)
	}
	for k, v := range map[string]string{
		"HOME":            b.dir,
		"TMPDIR":          b.dir,
		"XDG_CACHE_HOME":  cache,
		"XDG_CONFIG_HOME": config,
	} {
		if os.Getenv(k) == v {
			continue
		}
		if err := os.Setenv(k, v); err != nil {
			b.logf("env: 设置 %s 失败：%v", k, err)
		}
	}
	b.logf("env: HOME=%s TMPDIR=%s", os.Getenv("HOME"), os.Getenv("TMPDIR"))
}

// dialHost 是给 tsnet 用的宿主网络拨号器：域名只按 A 记录拨，不碰 IPv6。
//
// 为什么要管这件事。国内运营商到 controlplane.tailscale.com（Google Cloud）
// 的 IPv6 大多是「SYN 能过、随后连接被 abort」，日志里就是：
//
//	register request: ... read tcp [2408:...]:48620->[2606:b740:49::116]:80:
//	read: software caused connection abort
//
// tailscale 的 machine/register 就架在这条连接上。浏览器里点完授权显示
// Login successful，控制平面却没法把 node key 送回来——客户端一直
// loggedIn=false，界面永远停在「在浏览器里完成认证」。更麻烦的是连接已经
// 建立过，Happy Eyeballs 认为这一路可用，不会主动降到 IPv4，于是一直重试
// IPv6、一直失败。
//
// 所以这里自己把域名拆成 A 记录逐个拨；只有完全查不到 A 记录时才交回默认
// 行为。IPv6 字面量降不下来，原样拨即可。
func (b *Bridge) dialHost(ctx context.Context, network, address string) (net.Conn, error) {
	d := &net.Dialer{Timeout: 15 * time.Second}
	host, port, err := net.SplitHostPort(address)
	if err != nil {
		return d.DialContext(ctx, network, address)
	}
	// 已经是 IP 字面量：IPv4 直接拨，IPv6 没有对应的 A 记录可换。
	if net.ParseIP(host) != nil {
		return d.DialContext(ctx, network, address)
	}
	ips, err := net.DefaultResolver.LookupIP(ctx, "ip4", host)
	if err != nil || len(ips) == 0 {
		// 只有 AAAA 或者 DNS 本身就不通。这条是「为什么还连不上控制平面」
		// 最直接的证据，只记一次，别让重试把它刷走。
		if _, seen := dialNote.LoadOrStore(host+"/no-v4", true); !seen {
			b.logf("dial: %s 没有可用 A 记录（%v），退回默认拨号", host, err)
		}
		return d.DialContext(ctx, network, address)
	}
	v4net := network
	switch network {
	case "tcp":
		v4net = "tcp4"
	case "udp":
		v4net = "udp4"
	}
	var lastErr error
	for _, ip := range ips {
		c, err := d.DialContext(ctx, v4net, net.JoinHostPort(ip.String(), port))
		if err == nil {
			if _, seen := dialNote.LoadOrStore(host+"/v4-ok", true); !seen {
				b.logf("dial: %s 走 IPv4 %s（已绕开 IPv6）", host, ip.String())
			}
			return c, nil
		}
		lastErr = err
	}
	if lastErr == nil {
		lastErr = errors.New("no ipv4 address")
	}
	return nil, lastErr
}

// dialNote 只用来给「探测结论」去重：同一台主机只在第一次成功/失败时记日志，
// 否则 tailscale 的指数退避几秒钟就能把环形缓冲刷满。
var dialNote sync.Map

// logDialFail 把拨号失败写进日志，同样的错误只记一次。
func (b *Bridge) logDialFail(network, address string, err error) {
	msg := network + " " + address + ": " + err.Error()
	b.logMu.Lock()
	dup := msg == b.lastDialErr
	b.lastDialErr = msg
	b.dialErr = msg
	b.logMu.Unlock()
	if dup {
		return
	}
	b.logf("dial 失败：%s", msg)
}

// clearDialErr 在拨号恢复后把界面上的告警撤掉。
func (b *Bridge) clearDialErr() {
	b.logMu.Lock()
	had := b.dialErr != ""
	b.dialErr = ""
	b.lastDialErr = ""
	b.logMu.Unlock()
	if had {
		b.logf("dial: 网络恢复正常")
	}
}

// PeerEntry 是 tailnet 里的一台设备。
// App 拿它按服务端邮箱筛候选，再逐个探测 8090，找到服务端就不用人填地址。
type PeerEntry struct {
	LoginName string   `json:"login_name"`
	DNSName   string   `json:"dns_name"`
	IPs       []string `json:"ips"`
	Online    bool     `json:"online"`
}

type PeerList struct {
	Ok    bool        `json:"ok"`
	Peers []PeerEntry `json:"peers"`
	Error string      `json:"error,omitempty"`
}

// PeersJSON 列出 tailnet 里的所有设备（含登录邮箱和地址）。
// 注意用 Status 而不是 StatusWithoutPeers——后者不带 peer 列表。
func (b *Bridge) PeersJSON() (encoded string) {
	defer func() {
		if r := recover(); r != nil {
			_ = b.logPanic("PeersJSON", r)
			encoded = encodePeers(PeerList{Peers: []PeerEntry{}, Error: fmt.Sprintf("panic: %v", r)})
		}
	}()
	out := PeerList{Peers: []PeerEntry{}}
	b.mu.Lock()
	s := b.server
	b.mu.Unlock()
	if s == nil {
		out.Error = "bridge not started"
		return encodePeers(out)
	}
	client, err := s.LocalClient()
	if err != nil {
		out.Error = err.Error()
		return encodePeers(out)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	st, err := client.Status(ctx)
	cancel()
	if err != nil {
		out.Error = err.Error()
		return encodePeers(out)
	}
	for _, peer := range st.Peer {
		if peer == nil {
			continue
		}
		e := PeerEntry{
			DNSName: strings.TrimSuffix(peer.DNSName, "."),
			Online:  peer.Online,
			IPs:     []string{},
		}
		if u, ok := st.User[peer.UserID]; ok {
			e.LoginName = u.LoginName
		}
		for _, ip := range peer.TailscaleIPs {
			e.IPs = append(e.IPs, ip.String())
		}
		out.Peers = append(out.Peers, e)
	}
	out.Ok = true
	return encodePeers(out)
}

func encodePeers(p PeerList) string {
	b, _ := json.Marshal(p)
	return string(b)
}

// PeerInfo is the Tailscale identity of a target host, as seen by our node.
type PeerInfo struct {
	Ok        bool   `json:"ok"`
	Host      string `json:"host"`
	LoginName string `json:"login_name"`
	DNSName   string `json:"dns_name"`
	Error     string `json:"error,omitempty"`
}

// PeerIdentity resolves a tailnet IP or MagicDNS name to the Tailscale login
// name of that peer. Kotlin uses this to verify that the server it is about to
// contact belongs to the expected account before sending any request.
func (b *Bridge) PeerIdentity(host string) (encoded string) {
	defer func() {
		if r := recover(); r != nil {
			_ = b.logPanic("PeerIdentity", r)
			encoded = peerJSON(PeerInfo{Host: host, Error: fmt.Sprintf("panic: %v", r)})
		}
	}()
	info := PeerInfo{Host: host}
	b.mu.Lock()
	s := b.server
	b.mu.Unlock()
	if s == nil {
		info.Error = "bridge not started"
		return peerJSON(info)
	}
	client, err := s.LocalClient()
	if err != nil {
		info.Error = err.Error()
		return peerJSON(info)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	st, err := client.Status(ctx)
	cancel()
	if err != nil {
		info.Error = err.Error()
		return peerJSON(info)
	}

	h := strings.ToLower(strings.TrimSuffix(strings.TrimSpace(host), "."))
	if addr, e := netip.ParseAddr(h); e == nil {
		for _, peer := range st.Peer {
			if peer == nil {
				continue
			}
			for _, a := range peer.TailscaleIPs {
				if a == addr {
					return peerJSON(peerInfoOf(st, peer, host))
				}
			}
		}
	} else {
		for _, peer := range st.Peer {
			if peer == nil {
				continue
			}
			dns := strings.ToLower(strings.TrimSuffix(peer.DNSName, "."))
			if dns == h || strings.Split(dns, ".")[0] == h {
				return peerJSON(peerInfoOf(st, peer, host))
			}
		}
	}
	info.Error = "peer not found in tailnet"
	return peerJSON(info)
}

func peerInfoOf(st *ipnstate.Status, peer *ipnstate.PeerStatus, host string) PeerInfo {
	info := PeerInfo{Ok: true, Host: host, DNSName: peer.DNSName}
	if u, ok := st.User[peer.UserID]; ok {
		info.LoginName = u.LoginName
	}
	if info.LoginName == "" {
		info.Ok = false
		info.Error = "peer has no login identity"
	}
	return info
}

func peerJSON(p PeerInfo) string {
	b, _ := json.Marshal(p)
	return string(b)
}

// Close App  Start
func (b *Bridge) Close() (err error) {
	defer func() {
		if r := recover(); r != nil {
			err = b.logPanic("Close", r)
		}
	}()
	b.mu.Lock()
	server, ln := b.server, b.listener
	b.server, b.listener, b.port = nil, nil, 0
	b.mu.Unlock()

	if ln != nil {
		_ = ln.Close()
	}
	if server != nil {
		return server.Close()
	}
	return nil
}

// ----------------------------------------------------------------

func (b *Bridge) serve(ln net.Listener) {
	for {
		c, err := ln.Accept()
		if err != nil {
			return
		}
		go b.handle(c)
	}
}

func (b *Bridge) handle(client net.Conn) {
	defer client.Close()
	// 代理的每个连接都是独立 goroutine：这里 panic 同样会带走整个进程
	defer func() {
		if r := recover(); r != nil {
			_ = b.logPanic("proxy", r)
		}
	}()

	r := bufio.NewReader(client)
	first, err := r.ReadString('\n')
	if err != nil {
		return
	}
	header, err := readRest(r)
	if err != nil {
		return
	}

	fields := strings.Fields(first)
	if len(fields) < 3 {
		return
	}

	var target, rewritten string
	if fields[0] == "CONNECT" {
		// HTTPS CONNECT
		target = fields[1]
		b.mu.Lock()
		s := b.server
		b.mu.Unlock()
		if s == nil {
			fmt.Fprint(client, "HTTP/1.1 503 Tailscale bridge not started\r\n\r\n")
			return
		}
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		remote, err := s.Dial(ctx, "tcp", target)
		cancel()
		if err != nil {
			fmt.Fprintf(client, "HTTP/1.1 502 %s\r\n\r\n", strings.ReplaceAll(err.Error(), "\r", " "))
			return
		}
		defer remote.Close()
		if _, err := io.WriteString(client, "HTTP/1.1 200 Connection Established\r\n\r\n"); err != nil {
			return
		}
		pipeFromReader(r, client, remote)
		return
	}

	if fields[1] == "/ws" || !strings.Contains(fields[1], "://") {
		_, target, err = parseHost(header)
		if err != nil {
			fmt.Fprint(client, "HTTP/1.1 400 Bad Request\r\n\r\n")
			return
		}
		rewritten = first
	} else {
		//  HTTP METHOD http://host:port/path HTTP/1.1
		u, e := url.Parse(fields[1])
		if e != nil || u.Host == "" {
			fmt.Fprint(client, "HTTP/1.1 400 Bad Request\r\n\r\n")
			return
		}
		target = u.Host
		origin := &url.URL{Path: u.Path, RawQuery: u.RawQuery}
		rewritten = fields[0] + " " + origin.RequestURI() + " " + fields[2] + "\r\n"
	}

	b.mu.Lock()
	s := b.server
	b.mu.Unlock()
	if s == nil {
		fmt.Fprint(client, "HTTP/1.1 503 Tailscale bridge not started\r\n\r\n")
		return
	}

	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	remote, err := s.Dial(ctx, "tcp", target)
	cancel()
	if err != nil {
		fmt.Fprintf(client, "HTTP/1.1 502 %s\r\n\r\n", strings.ReplaceAll(err.Error(), "\r", " "))
		return
	}
	defer remote.Close()

	if _, err := io.WriteString(remote, rewritten+header); err != nil {
		return
	}
	// 关键：请求头和请求体是一起从 socket 读进来的。bufio.Reader 一次读 4KB，
	// 所以 readRest 读完头之后，**body 已经躺在 r 的缓冲区里，socket 上没有了**。
	// 直接从 client 拷的话这段 body 被永久丢掉：服务端等不到全部 body，
	// 请求永远不完成，客户端只能等到超时（手机端 20s → 「没发出去：timeout」）。
	// GET / WS 没有 body，所以只有 POST 会坏——这正好是「能收、不能发」的形状。
	pipeFromReader(r, client, remote)
}

// pipeFromReader 和 pipe 一样做双向搬运，但 client→remote 那一半从 r 读：
// r 的缓冲区里可能还压着已经读出来、socket 上已经不存在的字节（请求体、
// CONNECT 之后紧跟着的 TLS ClientHello）。丢掉它们就是「请求发不出去」。
func pipeFromReader(r *bufio.Reader, client, remote net.Conn) {
	done := make(chan struct{}, 1)
	go func() {
		// io.Copy 到 *bufio.Reader 会用它的 WriteTo：先吐缓冲区，再继续读 socket
		_, _ = io.Copy(remote, r)
		done <- struct{}{}
	}()
	_, _ = io.Copy(client, remote)
	<-done
}

func readRest(r *bufio.Reader) (string, error) {
	var sb strings.Builder
	for {
		line, err := r.ReadString('\n')
		if err != nil {
			return "", err
		}
		sb.WriteString(line)
		if line == "\r\n" || line == "\n" {
			return sb.String(), nil
		}
	}
}

func parseHost(header string) (string, string, error) {
	for _, line := range strings.Split(header, "\n") {
		if len(line) >= 5 && strings.EqualFold(line[:5], "Host:") {
			host := strings.TrimSpace(line[5:])
			return host, host, nil
		}
	}
	return "", "", errors.New("no Host header")
}

// net/http  Go gomobile
var _ = http.MethodGet
