window.WR = {
  tokenKey: "walrepro_token",
  role: null,
  _drawerHooks: [],
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (err) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (err) { /* 会话存储不可用时仍依赖登录接口返回 */ }
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Walrepro-Token"] = token;
    return h;
  },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (err) { /* 退出失败也回登录页 */ }
        this.setToken("");
        location.href = "/login";
      };
    }
    document.querySelectorAll("aside.wr-drawer a").forEach((a) => {
      const href = a.getAttribute("href") || "";
      if (href && location.pathname.endsWith(href)) a.classList.add("active");
    });
  },
  chipForStatus(st) {
    const s = String(st || "");
    const bad = ["撕裂", "截断", "校验坏", "缺口", "未过", "阻塞", "失败"];
    const good = ["通过", "已升正", "完好", "已重放", "已钉", "已装载", "在册"];
    if (bad.some((x) => s.indexOf(x) >= 0)) return '<span class="chip warn">' + s + "</span>";
    if (good.some((x) => s.indexOf(x) >= 0)) return '<span class="chip ok">' + s + "</span>";
    if (s.indexOf("重放中") >= 0 || s.indexOf("运行中锁") >= 0) return '<span class="chip lock">' + s + "</span>";
    return '<span class="chip">' + s + "</span>";
  },
  lockChip(locked, text) {
    const label = text || (locked ? "运行中锁" : "未上锁");
    return locked
      ? '<span class="chip lock">🔒 ' + label + "</span>"
      : '<span class="chip ok">🔓 ' + label + "</span>";
  },
  badgeChips(badges) {
    const list = badges || [];
    if (!list.length) return '<span class="muted">无徽标</span>';
    // 重放中徽与已改页宽徽互斥并写，服务端已保证不同时出现。
    return list.map((b) => this.chipForStatus(b)).join(" ");
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (err) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return; }
    this.role = me.user.role;
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "dispatcher") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = 0.55;
        el.querySelectorAll("input,button,select,textarea").forEach((node) => { node.disabled = true; });
      });
    }
    // 抽屉可能在 boot 完成前已渲染，按角色再同步一次禁用态。
    this._drawerHooks.forEach((hook) => {
      if (hook.state && hook.state.lastView && hook.reload) hook.reload().catch(() => {});
    });
    this.renderChainHint();
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = '<span class="chip ok">当前没有阻断提示</span>';
        return;
      }
      box.innerHTML = "<p class=\"muted\">共 " + data.count + " 条</p><ul>" +
        data.items.slice(0, 12).map((item) => "<li>" + this.chipForStatus(item.kind) + " " + item.ref + " · " + item.text + "</li>").join("") +
        "</ul>";
    }).catch((err) => { box.textContent = err.message || String(err); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    el.innerHTML = "<p>" + (readiness.summary_zh || "") + "</p>" + (readiness.checks || []).map((c) =>
      '<div class="chip ' + (c.ok ? "ok" : "warn") + '">' + c.title + "：" + (c.ok ? "可继续" : "阻断") + '</div> <span class="muted">' + c.detail + "</span><br/>"
    ).join("");
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.reason || ("HTTP " + r.status));
    return data;
  },
  async api(method, url, body) {
    if (method === "GET") return this.get(url);
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  renderTable(el, rows, prefer) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class=\"muted\">暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? [...new Set(prefer.concat(Object.keys(rows[0])))] : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map((k) => "<th>" + k + "</th>").join("") + "</tr></thead><tbody>" +
      rows.map((row) => "<tr>" + keys.map((k) => {
        if (k === "status") return "<td>" + WR.chipForStatus(row[k]) + "</td>";
        const val = row[k];
        return "<td>" + (val === undefined || val === null ? "" : val) + "</td>";
      }).join("") + "</tr>").join("") + "</tbody></table>";
  },
  renderTableRich(el, rows, prefer, renderers) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class=\"muted\">暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? [...new Set(prefer)] : Object.keys(rows[0]);
    const draw = renderers || {};
    el.innerHTML = "<table><thead><tr>" + keys.map((k) => "<th>" + k + "</th>").join("") + "</tr></thead><tbody>" +
      rows.map((row) => "<tr>" + keys.map((k) => {
        if (draw[k]) return "<td>" + draw[k](row[k], row) + "</td>";
        if (k === "status") return "<td>" + WR.chipForStatus(row[k]) + "</td>";
        const val = row[k];
        if (val !== null && typeof val === "object") return "<td class=\"muted\">" + JSON.stringify(val) + "</td>";
        return "<td>" + (val === undefined || val === null ? "" : val) + "</td>";
      }).join("") + "</tr>").join("") + "</tbody></table>";
  },
  PageWidthDrawer: {
    mount(boxId, opts) {
      const box = document.getElementById(boxId);
      if (!box) return null;
      const state = { instCode: (opts && opts.defaultInst) || "", lastView: null };
      box.innerHTML =
        '<div class="pw-head"><h3>页宽抽屉</h3><span id="pw-lock-' + boxId + '"></span></div>' +
        '<p class="muted">业务键的现行页态认本抽屉：重放进行中三面禁止改页宽，重放结束后三面同时放行新页宽。</p>' +
        '<div class="row">' +
        '<label>实例代号<input id="pw-inst-' + boxId + '" type="text" placeholder="如 ORD-01" value="" /></label>' +
        '<button type="button" id="pw-load-' + boxId + '">读取现行页态</button>' +
        "</div>" +
        '<pre id="pw-view-' + boxId + '" class="mono">尚未读取</pre>' +
        '<form id="pw-form-' + boxId + '" class="grid-form" data-write-only>' +
        '<label>新页宽字节<input id="pw-width-' + boxId + '" type="number" min="1" required /></label>' +
        '<button type="submit" id="pw-submit-' + boxId + '">改页宽</button>' +
        "</form>" +
        '<p id="pw-msg-' + boxId + '" class="muted"></p>';
      const $ = (suffix) => document.getElementById(suffix + boxId);
      const instInput = $("pw-inst-");
      instInput.value = state.instCode;
      const lockSpot = $("pw-lock-");
      const viewBox = $("pw-view-");
      const widthInput = $("pw-width-");
      const submitBtn = $("pw-submit-");
      const msg = $("pw-msg-");
      function setMsg(text, isErr) {
        msg.textContent = text || "";
        msg.classList.toggle("err", !!isErr);
      }
      async function load() {
        const code = instInput.value.trim();
        state.instCode = code;
        if (!code) { setMsg("先填实例代号", true); return; }
        try {
          const view = await WR.get("/api/page-width/view?inst_code=" + encodeURIComponent(code));
          state.lastView = view;
          render(view);
        } catch (ex) { setMsg(ex.message || String(ex), true); }
      }
      function render(view) {
        if (!view.found) {
          lockSpot.innerHTML = '<span class="chip warn">实例不在册</span>';
          viewBox.textContent = JSON.stringify(view, null, 2);
          widthInput.disabled = true;
          submitBtn.disabled = true;
          return;
        }
        lockSpot.innerHTML = WR.lockChip(view.locked, view.locked ? "运行中锁" : "未上锁");
        viewBox.textContent = JSON.stringify({
          inst_code: view.inst_code,
          page_bytes: view.page_bytes,
          frozen_page_bytes: view.frozen_page_bytes,
          active_replays: view.active_replays,
          badges: view.badges,
          changed_after_freeze: view.changed_after_freeze,
          ledger: view.ledger,
        }, null, 2);
        // 重放中：改页宽输入与按钮三面统一禁用，重放结束才恢复；
        // 只读角色即使未上锁也保持禁用，避免与 data-write-only 状态打架。
        const readonly = WR.role && WR.role !== "dispatcher";
        widthInput.disabled = !!view.locked || readonly;
        submitBtn.disabled = !!view.locked || readonly;
        setMsg(view.locked
          ? "崩溃重放未结束，库实例册/崩溃重放/WAL段装载三面禁止改页宽"
          : (readonly ? "只读账号不可写，仅查看现行页态" : "无运行中重放，可提交新页宽"), false);
      }
      $("pw-load-").onclick = () => load().catch((e) => setMsg(e.message || String(e), true));
      instInput.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); load(); } };
      $("pw-form-").onsubmit = async (e) => {
        e.preventDefault();
        const code = instInput.value.trim();
        const width = widthInput.value.trim();
        if (!code || !width) { setMsg("实例代号和新页宽都要填", true); return; }
        try {
          await WR.post("/api/page-width/change", { inst_code: code, page_bytes: width });
          setMsg("页宽已更新，三面口径已同步", false);
          await load();
        } catch (ex) {
          // 409：重放中改页宽被服务端拒收，刷新抽屉保持现行口径。
          setMsg(ex.message || String(ex), true);
          await load().catch(() => {});
        }
      };
      if (state.instCode) load().catch((e) => setMsg(e.message || String(e), true));
      const hook = { reload: load, state };
      WR._drawerHooks.push(hook);
      return hook;
    }
  },
  flash(msg, err) {
    const bar = document.getElementById("flash-bar");
    const text = String(msg && msg.message ? msg.message : msg);
    if (!bar) { alert(text); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!err);
    bar.textContent = text;
  }
};
WR.wireChrome();
