"""画面から変えられる設定。形は app-connector と同じ。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _word(v: str) -> str:
    if v.startswith("-") or any(c.isspace() or not c.isprintable() for c in v):
        raise ValueError(f"モデル名に使えない文字があります: {v}")
    return v


def check_word(v: str) -> str:
    return _word(v)


class ProviderChoice(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    enabled: bool = True
    command: str = ""
    model: str = ""
    effort: str = ""
    extra_models: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("model", "effort")
    @classmethod
    def _names(cls, v: str) -> str:
        return _word(v)

    @field_validator("extra_models")
    @classmethod
    def _models(cls, v: list[str]) -> list[str]:
        return [_word(x) for x in v]

    @field_validator("command")
    @classmethod
    def _command(cls, v: str) -> str:
        if v.startswith("-") or any(not c.isprintable() for c in v):
            raise ValueError("CLI の場所が正しくありません")
        return v


class ProxySettings(BaseModel):
    model_config = ConfigDict(extra="ignore")
    mode: Literal["none", "system", "http", "socks5"] = "none"
    host: str = ""
    port: int = Field(default=0, ge=0, le=65535)
    username: str = ""
    no_proxy: str = ""


class CommandSettings(BaseModel):
    """ファイル経由のコマンド実行(FEAT-040)。オフの間は何も動かさず、CLI の起動方法も変えない。"""

    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    # 実行の前に、そのつど確認する
    approve: bool = False
    # 実行場所に選べる範囲。空なら作業フォルダの中だけ
    root: str = ""
    max_parallel: int = 4
    # 時間のかかった依頼が終わったら、会話に知らせる
    notify: bool = True
    notify_after_sec: int = 15
    # 作業を任せるサービス。空なら依頼元と別のものを選ぶ
    task_provider: str = ""


class ServiceSettings(BaseModel):
    """外部サービスの操作(FEAT-041)。オフの間は何も動かさない。"""

    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    slack: bool = False
    notion: bool = False
    # AWS の操作(FEAT-044)
    aws: bool = False
    # PowerShell 7 の場所。空なら自動で探す
    pwsh: str = ""


class ChatSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")
    providers: list[ProviderChoice] = Field(default_factory=list)
    max_resident: int = 3
    prewarm: bool = False
    default_cwd: str = ""
    switch_when_pinned: bool = False
    idle_timeout_min: int = 10
    cooldown_min: int = 15
    permission_mode: Literal["default", "acceptEdits", "plan"] = "default"
    shell: str = ""
    proxy: ProxySettings = Field(default_factory=ProxySettings)
    history_days: int = Field(default=0, ge=0, le=36500)
    local_llm: bool = True
    theme: Literal["system", "light", "dark"] = "system"
    send_with_enter: bool = True
    commands: CommandSettings = Field(default_factory=CommandSettings)
    services: ServiceSettings = Field(default_factory=ServiceSettings)

    def checked(self) -> ChatSettings:
        """画面から来た値を整える。直せないものは断る。"""
        s = self.model_copy(deep=True)
        s.max_resident = min(max(s.max_resident, 1), 20)
        s.idle_timeout_min = min(max(s.idle_timeout_min, 1), 240)
        s.cooldown_min = min(max(s.cooldown_min, 1), 1440)
        s.commands.max_parallel = min(max(s.commands.max_parallel, 1), 16)
        s.commands.notify_after_sec = min(max(s.commands.notify_after_sec, 0), 3600)
        if s.commands.root and not Path(s.commands.root).is_dir():
            raise ValueError(f"実行できる場所が見つかりません: {s.commands.root}")
        if s.services.pwsh and (not Path(s.services.pwsh).is_absolute() or not Path(s.services.pwsh).is_file()):
            raise ValueError(f"PowerShell が見つかりません: {s.services.pwsh}")
        s.providers = list({p.id: p for p in reversed(s.providers)}.values())[::-1]
        if s.default_cwd and not Path(s.default_cwd).is_dir():
            raise ValueError(f"作業フォルダが見つかりません: {s.default_cwd}")
        if s.shell and (not Path(s.shell).is_absolute() or not Path(s.shell).is_file()):
            raise ValueError("シェルは実行ファイルの場所を / から指定してください")
        if s.proxy.mode in ("http", "socks5"):
            host = s.proxy.host.strip()
            if not host or not s.proxy.port:
                raise ValueError("プロキシのホストとポートを入力してください")
            if any(c.isspace() or c in "/@" for c in host):
                raise ValueError("プロキシのホスト名が正しくありません")
        return s
