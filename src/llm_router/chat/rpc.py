"""画面から呼ぶ操作。名前と形は app-connector と共通にする。"""

from __future__ import annotations

import base64
import binascii
import shlex
import time
from pathlib import Path
from typing import Any

from llm_router import __version__
from llm_router.chat import attachments
from llm_router.chat.engine import NEW_TITLE, Engine, SendOptions
from llm_router.chat.proxy import ProxyError, dial, resolve
from llm_router.chat.settings import ProxySettings, check_word

_VENDOR = Path(__file__).resolve().parent.parent / "web" / "static" / "ui" / "vendor"

GEMMA_TERMS_URL = "https://gemma.ai/resources/terms"
GEMMA_NOTICE = "Gemma is provided under and subject to the Gemma Terms of Use found at gemma.ai/resources/terms"


def _need(a: dict[str, Any], key: str) -> str:
    v = a.get(key)
    if not isinstance(v, str) or not v:
        raise ValueError(f"{key} がありません")
    return v


def _bytes(a: dict[str, Any], key: str) -> bytes:
    try:
        return base64.b64decode(_need(a, key), validate=True)
    except binascii.Error as exc:
        raise ValueError("データの形式が正しくありません") from exc


def _strings(a: dict[str, Any], key: str) -> list[str]:
    return [x for x in a.get(key) or [] if isinstance(x, str)]


def _folder(e: Engine, value: Any) -> str:
    d = value if isinstance(value, str) else ""
    if d and not e.trusted:
        raise ValueError("作業フォルダは管理者だけが変えられます")
    if d and not Path(d).is_dir():
        raise ValueError("作業フォルダが見つかりません")
    return d


async def call(e: Engine, name: str, a: dict[str, Any]) -> Any:
    st = e.store
    options = SendOptions(_strings(a, "connectors"), a.get("any_provider") is True)
    match name:
        case "bootstrap":
            return {
                "version": __version__, "settings": e.settings.model_dump(mode="json"), "providers": e.statuses(), "catalog": e.catalog(),
                "conversations": st.conversations(), "connectors": e.connector_view(), "running": list(e.turns), "approvals": e.approvals(),
                "workspace": str(e.place.workspace), "proxy_password_set": bool(e.proxy_password()), "free_shell": e.trusted,
                "commands": e.dispatcher.status(), "services": e.services.status(),
            }
        case "conversations.list":
            return st.conversations()
        case "conversations.search":
            return st.search(str(a.get("query") or ""))
        case "conversations.create":
            return st.create_conversation(NEW_TITLE, _folder(e, a.get("cwd")))
        case "conversations.get":
            cid = _need(a, "id")
            return {
                "conversation": st.conversation(cid), "messages": st.messages(cid), "attachments": st.attachments(cid), "runs": st.runs(cid),
                "running": cid in e.turns,
            }
        case "conversations.update":
            c = st.conversation(_need(a, "id"))
            if isinstance(a.get("title"), str) and a["title"].strip():
                c["title"] = a["title"].strip()[:200]
            if isinstance(a.get("provider"), str):
                if a["provider"] and a["provider"] not in e.orch.provider_configs:
                    raise ValueError("知らないサービスです")
                c["provider"] = a["provider"]
            for k in ("model", "effort"):
                if isinstance(a.get(k), str):
                    c[k] = check_word(a[k])
            if isinstance(a.get("cwd"), str):
                c["cwd"] = _folder(e, a["cwd"])
            if isinstance(a.get("pinned"), bool):
                c["pinned"] = a["pinned"]
            st.save_conversation(c)
            return c
        case "conversations.delete":
            await e.delete_conversation(_need(a, "id"))
        case "conversations.export":
            cid = _need(a, "id")
            out = [f"# {st.conversation(cid)['title']}\n"]
            for m in st.messages(cid):
                who = "利用者" if m["role"] == "user" else f"アシスタント {m['provider']}"
                out.append(f"\n## {who}\n\n{m['content']}\n")
            return "".join(out)
        case "chat.send":
            return e.send(_need(a, "conversation_id"), str(a.get("text") or ""), _strings(a, "attachments"), options)
        case "chat.retry":
            e.retry(_need(a, "message_id"), options)
        case "chat.stop":
            e.stop_turn(_need(a, "conversation_id"))
        case "chat.approve":
            await e.approve(_need(a, "conversation_id"), _need(a, "approval_id"), _need(a, "key"))
        case "attachments.add":
            # サーバ上のファイルを場所で指定する方法(path)は、ほかのファイルを読めてしまうので受け付けない
            cid = st.conversation(_need(a, "conversation_id"))["id"]
            at = attachments.save(e.attachments_dir, cid, _need(a, "name"), _bytes(a, "data"))
            st.add_attachment(at)
            return at
        case "attachments.remove":
            if path := st.remove_unsent_attachment(_need(a, "id")):
                Path(path).unlink(missing_ok=True)
        case "settings.get":
            return e.settings.model_dump(mode="json")
        case "settings.set":
            return (await e.update_settings(a.get("settings"))).model_dump(mode="json")
        case "providers.refresh":
            await e.refresh_providers()
            for p in e.statuses():
                if p["state"] == "auth_required" and await e.check_login(p["id"]):
                    e.reset_status(p["id"])
            return e.statuses()
        case "providers.reset":
            e.reset_status(_need(a, "id"))
            return e.statuses()
        case "providers.login":
            command = e._login_args(_need(a, "id"))
            return {"pane_id": await e.open_shell(a["id"], command), "command": shlex.join(command)}
        case "panes.list":
            return e.list_panes()
        case "panes.shell":
            command = None
            if text := a.get("command"):
                command = e.allowed_commands().get(str(text))
                if command is None:
                    raise ValueError("実行できない操作です")
            return {"pane_id": await e.open_shell(str(a.get("provider") or ""), command)}
        case "panes.view":
            return {"replay": await e.view_pane(_need(a, "id"))}
        case "panes.unview":
            e.unview_pane(_need(a, "id"))
        case "panes.write":
            await e.backend.user_input(e.owned_pane(_need(a, "id")), _bytes(a, "data"))
        case "panes.resize":
            await e.backend.resize(e.owned_pane(_need(a, "id")), int(a.get("cols") or 120), int(a.get("rows") or 40))
        case "panes.close":
            await e.close_pane(_need(a, "id"))
        case "connectors.list":
            return e.connector_view()
        case "connectors.refresh":
            return await e.refresh_connectors()
        case "mcp.add":
            return await e.mcp_command(_need(a, "provider"), "add", _need(a, "name"), _need(a, "target"))
        case "mcp.remove":
            return await e.mcp_command(_need(a, "provider"), "remove", _need(a, "name"))
        case "proxy.password":
            e.set_proxy_password(str(a.get("password") or ""))
        case "proxy.test":
            up = resolve(ProxySettings.model_validate(a.get("proxy")), e.proxy_password())
            t = time.monotonic()
            try:
                _, w = await dial(up, "api.anthropic.com", 443)
            except ProxyError as exc:
                raise ValueError(str(exc)) from exc
            w.close()
            return {"ms": int((time.monotonic() - t) * 1000), "via": f"{up.host}:{up.port}" if up else "直接"}
        case "services.status":
            return e.services.status()
        case "services.setup":
            await e.services.setup(_need(a, "service"))
            return e.services.status()
        case "services.setup.stop":
            await e.services.stop_setup()
        case "services.tools.remove":
            await e.services.remove_tools()
            return e.services.status()
        case "services.connect":
            return await e.services.connect(_need(a, "service"), _need(a, "token"))
        case "services.test":
            return await e.services.test(_need(a, "service"))
        case "services.aws.save":
            await e.services.save_aws(a)
            return e.services.status()
        case "services.aws.login":
            return {"pane_id": await e.services.login_aws()}
        case "services.token":
            e.services.set_token(_need(a, "service"), str(a.get("token") or ""))
            return e.services.status()
        case "audit.list":
            return st.audit_list(200)
        case "about.licenses":
            texts = [f"===== {f.suffix[1:]} =====\n\n{f.read_text(encoding='utf-8')}" for f in sorted(_VENDOR.glob("LICENSE.*"))]
            return {"gemma": GEMMA_NOTICE, "gemma_terms": GEMMA_TERMS_URL, "third_party": "\n".join(texts)}
        case _:
            raise ValueError(f"知らない操作です: {name}")
    return None
