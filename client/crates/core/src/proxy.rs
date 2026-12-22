//! CLI に渡すローカルの HTTP プロキシ。上流(HTTP / SOCKS5)へ中継する。
//! SOCKS5 に対応しない CLI でも使え、上流のパスワードを環境変数に出さずに済む。
use crate::settings::{ProxyMode, ProxySettings};
use anyhow::{bail, Context, Result};
use base64::{engine::general_purpose::STANDARD as B64, Engine as _};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, Shutdown, TcpListener, TcpStream, ToSocketAddrs};
use std::sync::{Arc, RwLock};
use std::time::Duration;

#[derive(Clone, Debug, PartialEq)]
pub struct Upstream {
    pub socks5: bool,
    pub host: String,
    pub port: u16,
    pub username: String,
    pub password: String,
}

pub struct Relay {
    port: u16,
    token: String,
    upstream: Arc<RwLock<Option<Upstream>>>,
}

impl Relay {
    pub fn start() -> Result<Relay> {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
        let port = listener.local_addr()?.port();
        let upstream: Arc<RwLock<Option<Upstream>>> = Arc::default();
        let token = uuid::Uuid::new_v4().simple().to_string();
        let (up, auth) = (upstream.clone(), format!("Basic {}", B64.encode(format!("ac:{token}"))));
        std::thread::Builder::new().name("proxy-relay".into()).spawn(move || {
            for c in listener.incoming().flatten() {
                let (up, auth) = (up.clone(), auth.clone());
                std::thread::spawn(move || {
                    let _ = serve(c, &up, &auth);
                });
            }
        })?;
        Ok(Relay { port, token, upstream })
    }

    /// 上流だけを差し替える。CLI を起動し直さなくても次の接続から効く。
    pub fn set(&self, u: Option<Upstream>) {
        *self.upstream.write().unwrap() = u;
    }
    pub fn upstream(&self) -> Option<Upstream> {
        self.upstream.read().unwrap().clone()
    }
    /// 同じ端末の他人に使われないよう、合言葉を含む。
    pub fn url(&self) -> String {
        format!("http://ac:{}@127.0.0.1:{}", self.token, self.port)
    }
    pub fn env(&self, s: &ProxySettings) -> Vec<(String, String)> {
        if self.upstream().is_none() {
            return vec![];
        }
        let mut no = vec!["localhost", "127.0.0.1", "::1"];
        no.extend(s.no_proxy.split([',', ' ', '\n']).map(str::trim).filter(|x| !x.is_empty()));
        let (url, no) = (self.url(), no.join(","));
        ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]
            .iter()
            .map(|k| (k.to_string(), url.clone()))
            .chain(["NO_PROXY", "no_proxy"].iter().map(|k| (k.to_string(), no.clone())))
            .collect()
    }
}

pub fn resolve(s: &ProxySettings, password: &str) -> Option<Upstream> {
    match s.mode {
        ProxyMode::None => None,
        ProxyMode::System => system_proxy(),
        m => Some(Upstream { socks5: m == ProxyMode::Socks5, host: s.host.trim().into(), port: s.port, username: s.username.clone(), password: password.into() }),
    }
}

fn system_proxy() -> Option<Upstream> {
    let quick = |p: &str, a: &[&str]| crate::cli::run(p, a, None, &[], Duration::from_secs(5)).ok().map(|o| o.text);
    if cfg!(target_os = "macos") {
        return parse_scutil(&quick("/usr/sbin/scutil", &["--proxy"])?);
    }
    if cfg!(windows) {
        return parse_registry(&quick("reg", &["query", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings"])?);
    }
    let v = ["https_proxy", "HTTPS_PROXY", "http_proxy"].iter().find_map(|k| std::env::var(k).ok())?;
    host_port(&v)
}

fn host_port(v: &str) -> Option<Upstream> {
    let (socks5, rest) = match v.split_once("://") {
        Some((s, r)) => (s.starts_with("socks"), r),
        None => (false, v),
    };
    let rest = rest.trim_end_matches('/');
    let (cred, addr) = rest.rsplit_once('@').map_or((None, rest), |(c, a)| (Some(c), a));
    let (host, port) = addr.rsplit_once(':')?;
    let (username, password) = cred.and_then(|c| c.split_once(':')).unwrap_or_default();
    Some(Upstream { socks5, host: host.into(), port: port.parse().ok()?, username: username.into(), password: password.into() })
}

fn parse_scutil(t: &str) -> Option<Upstream> {
    let get = |k: &str| t.lines().find_map(|l| l.trim().strip_prefix(k)?.trim().strip_prefix(':').map(|v| v.trim().to_string()));
    for (p, socks5) in [("HTTPS", false), ("HTTP", false), ("SOCKS", true)] {
        if get(&format!("{p}Enable")).as_deref() == Some("1") {
            let u = Upstream { socks5, host: get(&format!("{p}Proxy"))?, port: get(&format!("{p}Port"))?.parse().ok()?, username: String::new(), password: String::new() };
            return Some(u);
        }
    }
    None
}

fn parse_registry(t: &str) -> Option<Upstream> {
    let get = |k: &str| t.lines().find_map(|l| l.trim().strip_prefix(k)?.split_whitespace().nth(1).map(str::to_string));
    if get("ProxyEnable")? != "0x1" {
        return None;
    }
    let server = get("ProxyServer")?;
    if !server.contains('=') {
        return host_port(&server);
    }
    let pick = |k: &str| server.split(';').find_map(|p| p.strip_prefix(k));
    pick("https=").or(pick("http=")).and_then(host_port).or_else(|| host_port(&format!("socks5://{}", pick("socks=")?)))
}

fn split_target(t: &str, default: u16) -> Result<(String, u16)> {
    let (h, p) = match t.rsplit_once(':') {
        Some((h, p)) if !p.contains(']') => (h, p.parse().context("ポートが正しくありません")?),
        _ => (t, default),
    };
    Ok((h.trim_matches(['[', ']']).to_string(), p))
}

/// 上流を通して `host:port` につなぐ。
pub fn dial(up: Option<&Upstream>, host: &str, port: u16) -> Result<TcpStream> {
    let connect = |h: &str, p: u16| -> Result<TcpStream> {
        let mut last = None;
        for a in (h, p).to_socket_addrs().with_context(|| format!("{h} を解決できません"))? {
            match TcpStream::connect_timeout(&a, Duration::from_secs(10)) {
                Ok(s) => return Ok(s),
                Err(e) => last = Some(e),
            }
        }
        bail!("{h}:{p} に接続できません: {}", last.map(|e| e.to_string()).unwrap_or_default())
    };
    let Some(u) = up else { return connect(host, port) };
    let mut s = connect(&u.host, u.port)?;
    s.set_read_timeout(Some(Duration::from_secs(20)))?;
    if u.socks5 {
        socks5(&mut s, u, host, port)?;
    } else {
        let target = if host.contains(':') { format!("[{host}]:{port}") } else { format!("{host}:{port}") };
        write!(s, "CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{}\r\n", auth_header(u))?;
        let mut head = Vec::new();
        let mut b = [0u8; 1];
        while !head.ends_with(b"\r\n\r\n") {
            if s.read(&mut b)? == 0 || head.len() > 16 * 1024 {
                bail!("プロキシから応答がありません");
            }
            head.push(b[0]);
        }
        let line = String::from_utf8_lossy(&head).lines().next().unwrap_or_default().to_string();
        match line.split_whitespace().nth(1) {
            Some("200") => {}
            Some("407") => bail!("プロキシの認証に失敗しました"),
            _ => bail!("プロキシが接続を拒否しました: {line}"),
        }
    }
    s.set_read_timeout(None)?;
    Ok(s)
}

fn auth_header(u: &Upstream) -> String {
    if u.username.is_empty() {
        return String::new();
    }
    format!("Proxy-Authorization: Basic {}\r\n", B64.encode(format!("{}:{}", u.username, u.password)))
}

fn socks5(s: &mut TcpStream, u: &Upstream, host: &str, port: u16) -> Result<()> {
    s.write_all(if u.username.is_empty() { &[5, 1, 0] } else { &[5, 2, 0, 2] })?;
    let mut r = [0u8; 2];
    s.read_exact(&mut r)?;
    match r {
        [5, 0] => {}
        [5, 2] if !u.username.is_empty() => {
            if u.username.len() > 255 || u.password.len() > 255 {
                bail!("プロキシの利用者名かパスワードが長すぎます");
            }
            let mut m = vec![1, u.username.len() as u8];
            m.extend(u.username.bytes());
            m.push(u.password.len() as u8);
            m.extend(u.password.bytes());
            s.write_all(&m)?;
            s.read_exact(&mut r)?;
            if r[1] != 0 {
                bail!("プロキシの認証に失敗しました");
            }
        }
        _ => bail!("SOCKS5 の認証方式に対応していません"),
    }
    if host.len() > 255 {
        bail!("ホスト名が長すぎます");
    }
    // 名前解決もプロキシ側に任せる
    let mut m = vec![5, 1, 0, 3, host.len() as u8];
    m.extend(host.bytes());
    m.extend(port.to_be_bytes());
    s.write_all(&m)?;
    let mut h = [0u8; 4];
    s.read_exact(&mut h)?;
    if h[1] != 0 {
        bail!("SOCKS5 の接続に失敗しました(コード {})", h[1]);
    }
    let n = match h[3] {
        1 => 4,
        4 => 16,
        _ => {
            let mut l = [0u8; 1];
            s.read_exact(&mut l)?;
            l[0] as usize
        }
    };
    s.read_exact(&mut vec![0u8; n + 2])?;
    Ok(())
}

fn serve(client: TcpStream, upstream: &RwLock<Option<Upstream>>, auth: &str) -> Result<()> {
    client.set_read_timeout(Some(Duration::from_secs(30)))?;
    let mut r = BufReader::new(client.try_clone()?);
    let mut w = client.try_clone()?;
    let mut line = String::new();
    r.by_ref().take(16 * 1024).read_line(&mut line)?;
    let (mut headers, mut ok) = (Vec::new(), false);
    loop {
        let mut h = String::new();
        if r.by_ref().take(64 * 1024).read_line(&mut h)? == 0 || h.trim().is_empty() {
            break;
        }
        let (k, v) = h.split_once(':').unwrap_or((&h, ""));
        match k.to_ascii_lowercase().as_str() {
            "proxy-authorization" => ok = v.trim() == auth,
            "proxy-connection" | "connection" => {}
            _ => headers.push(h.trim_end().to_string()),
        }
        if headers.len() > 200 {
            bail!("ヘッダーが多すぎます");
        }
    }
    if !ok {
        w.write_all(b"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm=\"app-connector\"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")?;
        return Ok(());
    }
    let mut parts = line.split_whitespace();
    let (method, target) = (parts.next().unwrap_or_default(), parts.next().unwrap_or_default());
    let up = upstream.read().unwrap().clone();
    let result = if method == "CONNECT" {
        split_target(target, 443).and_then(|(h, p)| dial(up.as_ref(), &h, p)).inspect(|_| {
            let _ = w.write_all(b"HTTP/1.1 200 Connection established\r\n\r\n");
        })
    } else {
        let rest = target.strip_prefix("http://").context("対応していない要求です")?;
        let (hp, path) = rest.find('/').map_or((rest, "/"), |i| (&rest[..i], &rest[i..]));
        split_target(hp, 80).and_then(|(h, p)| dial(up.as_ref(), &h, p)).and_then(|mut s| {
            write!(s, "{method} {path} HTTP/1.1\r\n{}\r\nConnection: close\r\n\r\n", headers.join("\r\n"))?;
            Ok(s)
        })
    };
    let server = match result {
        Ok(s) => s,
        Err(e) => {
            let body = format!("app-connector: {e}");
            write!(w, "HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len())?;
            return Ok(());
        }
    };
    client.set_read_timeout(None)?;
    let mut to_server = server.try_clone()?;
    std::thread::spawn(move || {
        let _ = std::io::copy(&mut r, &mut to_server);
        let _ = to_server.shutdown(Shutdown::Write);
    });
    let mut from = &server;
    let _ = std::io::copy(&mut from, &mut w);
    let _ = w.shutdown(Shutdown::Write);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_os_settings() {
        let m = parse_scutil("<dictionary> {\n  HTTPSEnable : 1\n  HTTPSPort : 8080\n  HTTPSProxy : proxy.example\n}").unwrap();
        assert_eq!((m.host.as_str(), m.port, m.socks5), ("proxy.example", 8080, false));
        assert!(parse_scutil("HTTPSEnable : 0").is_none());
        let w = parse_registry("    ProxyEnable    REG_DWORD    0x1\n    ProxyServer    REG_SZ    http=a:1;https=b:2").unwrap();
        assert_eq!((w.host.as_str(), w.port), ("b", 2));
        assert!(parse_registry("    ProxyEnable    REG_DWORD    0x0\n    ProxyServer    REG_SZ    a:1").is_none());
    }

    /// 1 回だけ応える、認証付きの SOCKS5 / HTTP プロキシ。
    fn fake_upstream(socks: bool) -> u16 {
        let l = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = l.local_addr().unwrap().port();
        std::thread::spawn(move || {
            let (mut s, _) = l.accept().unwrap();
            if socks {
                let mut b = [0u8; 4];
                s.read_exact(&mut b).unwrap();
                assert_eq!(b, [5, 2, 0, 2]);
                s.write_all(&[5, 2]).unwrap();
                let mut b = [0u8; 9];
                s.read_exact(&mut b).unwrap();
                assert_eq!(&b, b"\x01\x04user\x02pw");
                s.write_all(&[1, 0]).unwrap();
                let mut b = vec![0u8; 5 + "example.test".len() + 2];
                s.read_exact(&mut b).unwrap();
                assert_eq!(&b[5..17], b"example.test");
                s.write_all(&[5, 0, 0, 1, 0, 0, 0, 0, 0, 0]).unwrap();
            } else {
                let mut r = BufReader::new(s.try_clone().unwrap());
                let mut head = String::new();
                while !head.ends_with("\r\n\r\n") {
                    r.read_line(&mut head).unwrap();
                }
                assert!(head.starts_with("CONNECT example.test:443") && head.contains("Proxy-Authorization: Basic dXNlcjpwdw=="), "{head}");
                s.write_all(b"HTTP/1.1 200 OK\r\n\r\n").unwrap();
            }
            let mut b = [0u8; 4];
            s.read_exact(&mut b).unwrap();
            assert_eq!(&b, b"ping");
            s.write_all(b"pong").unwrap();
        });
        port
    }

    #[test]
    fn relays_through_http_and_socks5_with_auth() {
        let relay = Relay::start().unwrap();
        assert!(relay.env(&ProxySettings::default()).is_empty());
        for socks5 in [true, false] {
            let port = fake_upstream(socks5);
            relay.set(Some(Upstream { socks5, host: "127.0.0.1".into(), port, username: "user".into(), password: "pw".into() }));
            assert!(relay.env(&ProxySettings::default()).iter().all(|(_, v)| !v.contains("user:pw")));
            let mut c = TcpStream::connect(("127.0.0.1", relay.port)).unwrap();
            write!(c, "CONNECT example.test:443 HTTP/1.1\r\nProxy-Authorization: Basic {}\r\n\r\n", B64.encode(format!("ac:{}", relay.token))).unwrap();
            let mut b = [0u8; 39];
            c.read_exact(&mut b).unwrap();
            assert!(b.starts_with(b"HTTP/1.1 200"));
            c.write_all(b"ping").unwrap();
            let mut b = [0u8; 4];
            c.read_exact(&mut b).unwrap();
            assert_eq!(&b, b"pong");
        }
    }

    #[test]
    fn strangers_cannot_use_the_relay() {
        let relay = Relay::start().unwrap();
        let mut c = TcpStream::connect(("127.0.0.1", relay.port)).unwrap();
        c.write_all(b"CONNECT example.test:443 HTTP/1.1\r\n\r\n").unwrap();
        let mut s = String::new();
        c.read_to_string(&mut s).unwrap();
        assert!(s.starts_with("HTTP/1.1 407"));
    }
}
