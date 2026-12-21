(() => {
  "use strict";

  let csrfToken = "";
  let currentProviders = [];
  let activeTerminal = "claude";
  let terminalSocket = null;
  let eventSocket = null;

  const loginForm = document.getElementById("login-form");
  const tokenInput = document.getElementById("token-input");
  const logoutBtn = document.getElementById("logout-btn");
  const dashboardMain = document.getElementById("dashboard-main");
  const statusBanner = document.getElementById("status-banner");
  const providerList = document.getElementById("provider-list");
  const authAlerts = document.getElementById("auth-alerts");
  const taskForm = document.getElementById("task-form");
  const sessionIdInput = document.getElementById("session-id-input");
  const promptInput = document.getElementById("prompt-input");
  const taskMeta = document.getElementById("task-meta");
  const taskOutput = document.getElementById("task-output");
  const terminalTabs = document.getElementById("terminal-tabs");
  const terminalView = document.getElementById("terminal-view");
  const terminalInputForm = document.getElementById("terminal-input-form");
  const terminalInput = document.getElementById("terminal-input");
  const refreshLogsBtn = document.getElementById("refresh-logs-btn");

  function readCookie(name) {
    const parts = document.cookie.split(";").map((c) => c.trim());
    for (const part of parts) {
      if (part.startsWith(name + "=")) {
        return decodeURIComponent(part.slice(name.length + 1));
      }
    }
    return "";
  }

  function showBanner(message, isError = false) {
    statusBanner.textContent = message;
    statusBanner.classList.remove("hidden", "error");
    if (isError) statusBanner.classList.add("error");
  }

  function clearBanner() {
    statusBanner.textContent = "";
    statusBanner.classList.add("hidden");
  }

  async function apiFetch(path, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    const method = (options.method || "GET").toUpperCase();
    if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
      headers["Content-Type"] = "application/json";
      const token = csrfToken || readCookie("llm_router_csrf");
      if (token) headers["X-CSRF-Token"] = token;
    }
    const resp = await fetch(path, Object.assign({}, options, { headers, credentials: "same-origin" }));
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const body = await resp.json();
        if (body && body.detail) detail = String(body.detail);
      } catch (_err) {
        // ignore
      }
      throw new Error(detail);
    }
    return resp.json();
  }

  function isSafeHttpUrl(raw) {
    try {
      const u = new URL(raw);
      return u.protocol === "https:" || u.protocol === "http:";
    } catch (_err) {
      return false;
    }
  }

  function renderProviders(providers) {
    currentProviders = providers;
    providerList.replaceChildren();
    authAlerts.replaceChildren();

    // Dynamically rebuild terminal tabs for cli_pty providers
    terminalTabs.replaceChildren();
    const ptyProviders = providers.filter((p) => (p.provider_type || "cli_pty") === "cli_pty");
    if (ptyProviders.length > 0 && !ptyProviders.some((p) => p.name === activeTerminal)) {
      activeTerminal = ptyProviders[0].name;
    }
    ptyProviders.forEach((p) => {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.dataset.provider = p.name;
      tab.className = p.name === activeTerminal ? "tab active" : "tab";
      tab.textContent = p.name;
      terminalTabs.appendChild(tab);
    });

    providers.forEach((p, idx) => {
      const card = document.createElement("div");
      card.className = "provider-card";

      const left = document.createElement("div");
      const title = document.createElement("strong");
      const typeLabel = p.provider_type && p.provider_type !== "cli_pty" ? ` [${p.provider_type}]` : "";
      title.textContent = `${idx + 1}. ${p.name}${typeLabel}`;
      const badge = document.createElement("span");
      badge.className = `badge ${p.status}`;
      badge.textContent = p.status;
      left.appendChild(title);
      left.appendChild(badge);
      if (p.last_error) {
        const errEl = document.createElement("div");
        errEl.className = "meta";
        errEl.textContent = p.last_error;
        left.appendChild(errEl);
      }

      const actions = document.createElement("div");
      actions.className = "actions";

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "secondary";
      upBtn.textContent = "上へ";
      upBtn.disabled = idx === 0;
      upBtn.addEventListener("click", () => movePriority(idx, idx - 1));

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "secondary";
      downBtn.textContent = "下へ";
      downBtn.disabled = idx === providers.length - 1;
      downBtn.addEventListener("click", () => movePriority(idx, idx + 1));

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.textContent = p.enabled ? "無効化" : "有効化";
      toggleBtn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/v1/providers/${encodeURIComponent(p.name)}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: !p.enabled }),
          });
          await loadProviders();
        } catch (err) {
          showBanner(String(err.message || err), true);
        }
      });

      actions.appendChild(upBtn);
      actions.appendChild(downBtn);
      actions.appendChild(toggleBtn);

      if ((p.provider_type || "cli_pty") === "cli_pty") {
        const loginBtn = document.createElement("button");
        loginBtn.type = "button";
        loginBtn.className = "warn";
        loginBtn.textContent = "ログイン";
        loginBtn.addEventListener("click", async () => {
          try {
            await apiFetch(`/api/v1/providers/${encodeURIComponent(p.name)}`, {
              method: "PATCH",
              body: JSON.stringify({ action: "login" }),
            });
            selectTerminal(p.name);
            await loadProviders();
            showBanner(`${p.name} のログインフローを開始しました。`);
          } catch (err) {
            showBanner(String(err.message || err), true);
          }
        });
        actions.appendChild(loginBtn);
      }

      card.appendChild(left);
      card.appendChild(actions);
      providerList.appendChild(card);

      if (p.status === "AUTH_REQUIRED") {
        const box = document.createElement("div");
        box.className = "auth-alert-box";
        const heading = document.createElement("strong");
        heading.textContent = `[ログイン必要] ${p.name}`;
        box.appendChild(heading);

        if (p.auth_url && isSafeHttpUrl(p.auth_url)) {
          const line = document.createElement("div");
          const link = document.createElement("a");
          link.href = p.auth_url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = p.auth_url;
          line.appendChild(link);
          box.appendChild(line);
        }
        if (p.device_code) {
          const codeLine = document.createElement("div");
          codeLine.textContent = `Device Code: ${p.device_code}`;
          box.appendChild(codeLine);
        }
        authAlerts.appendChild(box);
      }
    });
  }

  async function movePriority(fromIdx, toIdx) {
    const names = currentProviders.map((p) => p.name);
    const [item] = names.splice(fromIdx, 1);
    names.splice(toIdx, 0, item);
    try {
      const updated = await apiFetch("/api/v1/providers/priority", {
        method: "PUT",
        body: JSON.stringify({ priority: names }),
      });
      renderProviders(updated);
    } catch (err) {
      showBanner(String(err.message || err), true);
    }
  }

  async function loadProviders() {
    const data = await apiFetch("/api/v1/providers");
    renderProviders(data);
  }

  async function loadLogs(provider) {
    try {
      const data = await apiFetch(`/api/v1/providers/${encodeURIComponent(provider)}/logs`);
      terminalView.textContent = data.screen || data.recent_output || "(出力なし)";
      terminalView.scrollTop = terminalView.scrollHeight;
    } catch (err) {
      showBanner(String(err.message || err), true);
    }
  }

  function wsProto() {
    return window.location.protocol === "https:" ? "wss:" : "ws:";
  }

  function connectTerminal(provider) {
    if (terminalSocket) {
      terminalSocket.close();
      terminalSocket = null;
    }
    terminalView.textContent = "";
    const url = `${wsProto()}//${window.location.host}/ws/terminal/${encodeURIComponent(provider)}`;
    terminalSocket = new WebSocket(url);
    terminalSocket.onmessage = (ev) => {
      terminalView.textContent += ev.data;
      if (terminalView.textContent.length > 65536) {
        terminalView.textContent = terminalView.textContent.slice(-49152);
      }
      terminalView.scrollTop = terminalView.scrollHeight;
    };
    loadLogs(provider);
  }

  function connectEvents() {
    if (eventSocket) eventSocket.close();
    const url = `${wsProto()}//${window.location.host}/ws/events`;
    eventSocket = new WebSocket(url);
    eventSocket.onmessage = () => {
      loadProviders().catch(() => {});
    };
  }

  function selectTerminal(provider) {
    activeTerminal = provider;
    Array.from(terminalTabs.querySelectorAll("button")).forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.provider === provider);
    });
    connectTerminal(provider);
  }

  function setAuthenticatedUI(authed) {
    loginForm.classList.toggle("hidden", authed);
    logoutBtn.classList.toggle("hidden", !authed);
    dashboardMain.classList.toggle("hidden", !authed);
  }

  loginForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    clearBanner();
    const token = tokenInput.value.trim();
    tokenInput.value = "";
    try {
      const res = await fetch("/api/v1/auth/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ token }),
      });
      if (!res.ok) throw new Error("トークンが無効です");
      const data = await res.json();
      csrfToken = data.csrf_token || readCookie("llm_router_csrf");
      setAuthenticatedUI(true);
      await loadProviders();
      connectEvents();
      selectTerminal(activeTerminal);
    } catch (err) {
      showBanner(String(err.message || err), true);
    }
  });

  logoutBtn.addEventListener("click", async () => {
    try {
      await apiFetch("/api/v1/auth/logout", { method: "POST" });
    } catch (_err) {
      // ignore
    }
    csrfToken = "";
    if (terminalSocket) terminalSocket.close();
    if (eventSocket) eventSocket.close();
    window.location.reload();
  });

  taskForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    clearBanner();
    const prompt = promptInput.value.trim();
    if (!prompt) return;
    const sessionId = sessionIdInput.value.trim() || null;
    taskMeta.textContent = "実行中...";
    taskOutput.textContent = "";
    try {
      const res = await apiFetch("/api/v1/tasks", {
        method: "POST",
        body: JSON.stringify({ prompt, session_id: sessionId }),
      });
      if (res.session_id && !sessionIdInput.value.trim()) {
        sessionIdInput.value = res.session_id;
      }
      taskMeta.textContent = `status=${res.status} | provider=${res.provider || "none"} | handoff=${res.handoff_used} | session=${res.session_id}`;
      taskOutput.textContent = res.output || res.error || "";
      await loadProviders();
    } catch (err) {
      taskMeta.textContent = "エラー";
      showBanner(String(err.message || err), true);
    }
  });

  terminalTabs.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-provider]");
    if (btn) selectTerminal(btn.dataset.provider);
  });

  terminalInputForm.addEventListener("submit", (ev) => {
    ev.preventDefault();
    if (!terminalSocket || terminalSocket.readyState !== WebSocket.OPEN) return;
    const val = terminalInput.value;
    terminalInput.value = "";
    terminalSocket.send(JSON.stringify({ type: "input", data: val + "\r" }));
  });

  refreshLogsBtn.addEventListener("click", () => loadLogs(activeTerminal));

  // Check existing HttpOnly cookie session on page load
  apiFetch("/api/v1/auth/me")
    .then(async () => {
      csrfToken = readCookie("llm_router_csrf");
      setAuthenticatedUI(true);
      await loadProviders();
      connectEvents();
      selectTerminal(activeTerminal);
    })
    .catch(() => {
      setAuthenticatedUI(false);
    });
})();
