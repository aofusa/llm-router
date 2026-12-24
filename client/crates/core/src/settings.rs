use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct ProviderSettings {
    pub id: String,
    pub enabled: bool,
    /// 空なら自動で探す。
    pub command: String,
    pub model: String,
    pub effort: String,
    /// 選択肢に加えるモデル名。
    pub extra_models: Vec<String>,
}

impl Default for ProviderSettings {
    fn default() -> Self {
        ProviderSettings { id: String::new(), enabled: true, command: String::new(), model: String::new(), effort: String::new(), extra_models: vec![] }
    }
}

#[derive(Clone, Copy, Debug, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ProxyMode {
    #[default]
    None,
    System,
    Http,
    Socks5,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct ProxySettings {
    pub mode: ProxyMode,
    pub host: String,
    pub port: u16,
    pub username: String,
    pub no_proxy: String,
}

/// ファイル経由のコマンド実行(FEAT-040)。
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct CommandSettings {
    /// オフの間は何も動かさず、CLI の起動方法も変えない。
    pub enabled: bool,
    /// 実行の前に、そのつど確認する。
    pub approve: bool,
    /// 実行場所に選べる範囲。空なら作業フォルダの中だけ。
    pub root: String,
    pub max_parallel: usize,
    /// 時間のかかった依頼が終わったら、会話に知らせる。
    pub notify: bool,
    pub notify_after_sec: u64,
    /// 作業を任せるサービス。空なら依頼元と別のものを選ぶ。
    pub task_provider: String,
}

impl Default for CommandSettings {
    fn default() -> Self {
        CommandSettings { enabled: false, approve: false, root: String::new(), max_parallel: 4, notify: true, notify_after_sec: 15, task_provider: String::new() }
    }
}

/// 外部サービスの操作(FEAT-041)。
#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct ServiceSettings {
    pub enabled: bool,
    pub slack: bool,
    pub notion: bool,
    /// PowerShell 7 の場所。空なら自動で探す。
    pub pwsh: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct Settings {
    /// 並び順がそのまま優先度。
    pub providers: Vec<ProviderSettings>,
    pub max_resident: usize,
    pub prewarm: bool,
    /// 空ならアプリ専用のフォルダ。
    pub default_cwd: String,
    /// サービスを指定した会話でも、使えないときに自動で切り替える。
    pub switch_when_pinned: bool,
    /// 出力が止まってから時間切れとみなすまで。
    pub idle_timeout_min: u64,
    /// 制限や障害のあと、再び試すまで。
    pub cooldown_min: u64,
    /// CLI の承認方法(default / acceptEdits / plan)。
    pub permission_mode: String,
    pub shell: String,
    pub proxy: ProxySettings,
    /// 0 なら消さない。
    pub history_days: u32,
    pub local_llm: bool,
    pub theme: String,
    pub send_with_enter: bool,
    pub commands: CommandSettings,
    pub services: ServiceSettings,
}

impl Default for Settings {
    fn default() -> Self {
        let p = |id: &str| ProviderSettings { id: id.into(), ..Default::default() };
        Settings {
            providers: vec![p("claude"), p("grok")],
            max_resident: 3,
            prewarm: true,
            default_cwd: String::new(),
            switch_when_pinned: false,
            idle_timeout_min: 10,
            cooldown_min: 15,
            permission_mode: "default".into(),
            shell: String::new(),
            proxy: ProxySettings::default(),
            history_days: 0,
            local_llm: true,
            theme: "system".into(),
            send_with_enter: true,
            commands: CommandSettings::default(),
            services: ServiceSettings::default(),
        }
    }
}

impl Settings {
    /// 画面から来た値を検査して整える。
    pub fn validate(mut self) -> Result<Settings, String> {
        self.max_resident = self.max_resident.clamp(1, 20);
        self.idle_timeout_min = self.idle_timeout_min.clamp(1, 240);
        self.cooldown_min = self.cooldown_min.clamp(1, 1440);
        if !["default", "acceptEdits", "plan"].contains(&self.permission_mode.as_str()) {
            return Err("承認方法の値が正しくありません".into());
        }
        if !["system", "light", "dark"].contains(&self.theme.as_str()) {
            return Err("外観の値が正しくありません".into());
        }
        let mut seen = std::collections::HashSet::new();
        self.providers.retain(|p| seen.insert(p.id.clone()));
        for p in &self.providers {
            if ac_providers::Adapter::new(&p.id).is_none() {
                return Err(format!("知らないサービスです: {}", p.id));
            }
            let words = [&p.model, &p.effort].into_iter().chain(&p.extra_models);
            for w in words {
                if w.starts_with('-') || w.chars().any(|c| c.is_control() || c.is_whitespace()) {
                    return Err(format!("モデル名に使えない文字があります: {w}"));
                }
            }
            if p.command.starts_with('-') || p.command.chars().any(char::is_control) {
                return Err("CLI の場所が正しくありません".into());
            }
        }
        self.commands.max_parallel = self.commands.max_parallel.clamp(1, 16);
        self.commands.notify_after_sec = self.commands.notify_after_sec.min(3600);
        let t = &self.commands.task_provider;
        if !t.is_empty() && ac_providers::Adapter::new(t).is_none() {
            return Err(format!("知らないサービスです: {t}"));
        }
        for dir in [&self.default_cwd, &self.commands.root] {
            if !dir.is_empty() && !std::path::Path::new(dir).is_dir() {
                return Err(format!("作業フォルダが見つかりません: {dir}"));
            }
        }
        if !self.services.pwsh.is_empty() && !std::path::Path::new(&self.services.pwsh).is_file() {
            return Err(format!("PowerShell が見つかりません: {}", self.services.pwsh));
        }
        let px = &self.proxy;
        if matches!(px.mode, ProxyMode::Http | ProxyMode::Socks5) {
            if px.host.trim().is_empty() || px.port == 0 {
                return Err("プロキシのホストとポートを入力してください".into());
            }
            if px.host.chars().any(|c| c.is_whitespace() || c.is_control() || matches!(c, '/' | '@')) {
                return Err("プロキシのホスト名が正しくありません".into());
            }
        }
        Ok(self)
    }
}
