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
	"strings"
	"sync"
	"time"

	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tsnet"
	"tailscale.com/types/logger"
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
	err      string
	starting bool // s.Start() 正在跑：这段时间 server 还是 nil，但状态得报「启动中」
}

// New dir  App Android  filesDir/tsnet
func New(dir, controlURL, hostname string) *Bridge {
	return &Bridge{dir: dir, control: controlURL, hostname: hostname}
}

// Start
//
//	StatusJSON  state / auth_url
func (b *Bridge) Start() error {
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
		Logf:       logger.Discard,
		UserLogf:   logger.Discard,
		// SystemDial 必须显式给。不设的话 tsnet 会拿 netmon 去构造
		// netns.Dialer，而 Android 上 netmon 是被降级成静态快照的（没有接口
		// 信息），构造出来的 dialer 会让所有 host 网络连接失败——连 control
		// server 和 DERP 都连不上，节点照样起不来。这里直接用系统 dialer。
		SystemDial: func(ctx context.Context, network, address string) (net.Conn, error) {
			var d net.Dialer
			return d.DialContext(ctx, network, address)
		},
	}
	// 关键：s.Start() 会做网络和磁盘初始化，可能耗时数秒甚至卡住。
	// 以前这里全程持着 b.mu，而 Kotlin 每秒都调 StatusJSON/ProxyPort，
	// 一旦它卡住，主线程就等锁冻死——表现就是「点按钮毫无反应」。
	if err := s.Start(); err != nil {
		return fail(err)
	}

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
	return nil
}

// ProxyPort 0
func (b *Bridge) ProxyPort() int {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.port
}

// StartLogin  URL
func (b *Bridge) StartLogin() error {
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
func (b *Bridge) Logout() error {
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
func (b *Bridge) StatusJSON() string {
	b.mu.Lock()
	s, port, lastErr, starting := b.server, b.port, b.err, b.starting
	b.mu.Unlock()

	snap := Snapshot{ProxyPort: port, Error: lastErr}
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
	return encode(snap)
}

func encode(s Snapshot) string {
	b, _ := json.Marshal(s)
	return string(b)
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
func (b *Bridge) PeersJSON() string {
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
func (b *Bridge) PeerIdentity(host string) string {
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
func (b *Bridge) Close() error {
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
		pipe(client, remote)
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
	pipe(client, remote)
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

func pipe(a, b net.Conn) {
	done := make(chan struct{}, 1)
	go func() {
		_, _ = io.Copy(b, a)
		if c, ok := a.(*net.TCPConn); ok {
			_ = c.CloseWrite()
		}
		done <- struct{}{}
	}()
	_, _ = io.Copy(a, b)
	<-done
}

// net/http  Go gomobile
var _ = http.MethodGet
