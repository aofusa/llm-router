//! 本体と、同じ実行ファイルの別の顔(hook / list / attach / show)をつなぐローカルの接続口。
//! Unix ソケット(0600)/ 名前付きパイプに加え、利用者だけが読めるファイルの合言葉で確かめる。
use anyhow::{bail, Context, Result};
use interprocess::local_socket::{prelude::*, GenericFilePath, GenericNamespaced, ListenerOptions, Name, Stream};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::Arc;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Endpoint {
    pub address: String,
    pub token: String,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
pub enum Request {
    Ping,
    Show,
    List,
    Hook { pane: String, provider: String, payload: Value },
    Attach { pane: String, rows: u16, cols: u16 },
    Resize { pane: String, rows: u16, cols: u16 },
    /// 画面と同じ操作を呼ぶ。
    Rpc { name: String, args: Value },
    /// 窓なしの本体を終える。
    Quit,
}

#[derive(Serialize, Deserialize)]
struct Envelope {
    token: String,
    request: Request,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Response {
    pub ok: bool,
    #[serde(default)]
    pub data: Value,
}

fn name(address: &str) -> Result<Name<'_>> {
    Ok(if cfg!(windows) { address.to_ns_name::<GenericNamespaced>()? } else { address.to_fs_name::<GenericFilePath>()? })
}

fn endpoint_file(data_dir: &Path) -> PathBuf {
    data_dir.join("endpoint.json")
}

/// 利用者だけが読めるファイルを、途中の状態を見せずに書く。
pub fn write_private(path: &Path, body: &[u8]) -> Result<()> {
    let tmp = path.with_extension(format!("tmp{}", std::process::id()));
    let mut o = std::fs::OpenOptions::new();
    o.write(true).create(true).truncate(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        o.mode(0o600);
    }
    let mut f = o.open(&tmp)?;
    f.write_all(body)?;
    f.sync_all()?;
    drop(f);
    std::fs::rename(&tmp, path)?;
    Ok(())
}

pub trait Handler: Send + Sync + 'static {
    fn handle(&self, request: Request) -> Response;
    fn attach(&self, pane: &str) -> Option<Arc<crate::Pane>>;
}

fn socket_address(data_dir: &Path) -> Result<String> {
    let id = uuid::Uuid::new_v4().simple().to_string();
    if cfg!(windows) {
        return Ok(format!("app-connector-{id}"));
    }
    // Unix ソケットのパスは約 100 バイトまで
    let p = data_dir.join("ipc.sock");
    if p.as_os_str().len() < 100 {
        // 前回の異常終了で残った自分のソケット
        let _ = std::fs::remove_file(&p);
        return Ok(p.to_string_lossy().into_owned());
    }
    let dir = std::env::temp_dir().join(format!("ac-{}", &id[..8]));
    if dir.as_os_str().len() > 96 {
        bail!("データ保存先のパスが長すぎます");
    }
    std::fs::create_dir_all(&dir)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700))?;
    }
    Ok(dir.join("s").to_string_lossy().into_owned())
}

pub fn serve(data_dir: &Path, handler: Arc<dyn Handler>) -> Result<Endpoint> {
    let ep = Endpoint { address: socket_address(data_dir)?, token: uuid::Uuid::new_v4().simple().to_string() };
    let listener = ListenerOptions::new().name(name(&ep.address)?).create_sync().context("接続口を開けません")?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&ep.address, std::fs::Permissions::from_mode(0o600))?;
    }
    write_private(&endpoint_file(data_dir), &serde_json::to_vec(&ep)?)?;
    let token = ep.token.clone();
    std::thread::Builder::new().name("ipc".into()).spawn(move || {
        for conn in listener.incoming().flatten() {
            let (h, t) = (handler.clone(), token.clone());
            std::thread::spawn(move || {
                let _ = serve_conn(conn, &t, h);
            });
        }
    })?;
    Ok(ep)
}

fn serve_conn(conn: Stream, token: &str, handler: Arc<dyn Handler>) -> Result<()> {
    let mut r = BufReader::new(conn);
    let mut line = String::new();
    r.by_ref().take(16 * 1024 * 1024).read_line(&mut line)?;
    let env: Envelope = serde_json::from_str(&line)?;
    let same = env.token.len() == token.len() && env.token.bytes().zip(token.bytes()).fold(0u8, |a, (x, y)| a | (x ^ y)) == 0;
    if !same {
        bail!("合言葉が違います");
    }
    let Request::Attach { pane, rows, cols } = &env.request else {
        let res = handler.handle(env.request);
        return reply(r.get_mut(), &res);
    };
    let Some(p) = handler.attach(pane) else {
        return reply(r.get_mut(), &Response { ok: false, data: "ペインがありません".into() });
    };
    let _ = p.resize(*rows, *cols);
    reply(r.get_mut(), &Response { ok: true, data: Value::Null })?;
    let (replay, rx) = p.attach();
    let conn = Arc::new(r.into_inner());
    let out = conn.clone();
    std::thread::spawn(move || -> std::io::Result<()> {
        (&*out).write_all(&replay)?;
        for chunk in rx {
            (&*out).write_all(&chunk)?;
        }
        Ok(())
    });
    let mut buf = [0u8; 4096];
    while let Ok(n) = (&*conn).read(&mut buf) {
        if n == 0 || p.user_input(&buf[..n]).is_err() {
            break;
        }
    }
    Ok(())
}

fn reply(w: &mut impl Write, res: &Response) -> Result<()> {
    let mut b = serde_json::to_vec(res)?;
    b.push(b'\n');
    w.write_all(&b)?;
    w.flush()?;
    Ok(())
}

pub fn load_endpoint(data_dir: &Path) -> Result<Endpoint> {
    let b = std::fs::read(endpoint_file(data_dir)).context("app-connector が起動していません")?;
    Ok(serde_json::from_slice(&b)?)
}

fn connect(ep: &Endpoint, request: Request) -> Result<(Response, BufReader<Stream>)> {
    let mut s = Stream::connect(name(&ep.address)?).context("app-connector に接続できません")?;
    let mut b = serde_json::to_vec(&Envelope { token: ep.token.clone(), request })?;
    b.push(b'\n');
    s.write_all(&b)?;
    s.flush()?;
    let mut r = BufReader::new(s);
    let mut line = String::new();
    r.read_line(&mut line)?;
    if line.is_empty() {
        bail!("接続を拒否されました");
    }
    Ok((serde_json::from_str(&line)?, r))
}

pub fn call(ep: &Endpoint, request: Request) -> Result<Response> {
    Ok(connect(ep, request)?.0)
}

/// 接続後は、読み書きともペインの生データになる。
pub fn open_attach(ep: &Endpoint, pane: &str, rows: u16, cols: u16) -> Result<BufReader<Stream>> {
    let (res, r) = connect(ep, Request::Attach { pane: pane.into(), rows, cols })?;
    if !res.ok {
        bail!("{}", res.data.as_str().unwrap_or("接続できません"));
    }
    Ok(r)
}

/// `app-connector hook` の本体。CLI から標準入力で届いた内容を伝え、返事があれば標準出力に書く。
/// 管理下のペイン以外では何もしない。失敗しても CLI の動作は妨げない。
pub fn run_hook() {
    let var = |k: &str| std::env::var(k).ok().filter(|v| !v.is_empty());
    let (Some(pane), Some(dir)) = (var("APP_CONNECTOR_PANE"), var("APP_CONNECTOR_DATA_DIR")) else { return };
    let mut body = String::new();
    if std::io::stdin().read_to_string(&mut body).is_err() {
        return;
    }
    let Ok(payload) = serde_json::from_str::<Value>(&body) else { return };
    let send = || -> Result<Response> {
        let ep = load_endpoint(Path::new(&dir))?;
        call(&ep, Request::Hook { pane, provider: var("APP_CONNECTOR_PROVIDER").unwrap_or_default(), payload })
    };
    if let Ok(r) = send() {
        if r.data.is_object() {
            println!("{}", r.data);
        }
    }
}
