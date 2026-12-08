window.TC = {
  tokenKey: "tirecure_token",
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (_) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (_) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Tirecure-Token"] = token;
    return h;
  },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (_) {}
        this.setToken("");
        location.href = "/login";
      };
    }
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (_) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return; }
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "dispatcher") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = .5;
        el.querySelectorAll("input,button,select").forEach(i => i.disabled = true);
      });
    }
    this.renderChainHint();
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = '<span class="chip ok">当前无阻断提示</span>';
        return;
      }
      box.innerHTML = `<p class="muted">共 ${data.count} 条</p><ul>` +
        data.items.slice(0, 12).map(i => `<li><span class="chip warn">${i.kind}</span> ${i.ref} · ${i.text}</li>`).join("") +
        "</ul>";
    }).catch((e) => { box.textContent = e.message || String(e); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    el.innerHTML = `<p>${readiness.summary_zh || ""}</p>` + (readiness.checks || []).map(c =>
      `<div class="chip ${c.ok ? "ok" : "warn"}">${c.title}: ${c.ok ? "可继续" : "阻断"}</div> <span class="muted">${c.detail}</span><br/>`
    ).join("");
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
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
    const keys = prefer && prefer.length ? [...new Set([...prefer, ...Object.keys(rows[0])])] : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map(k => `<th>${k}</th>`).join("") + "</tr></thead><tbody>" +
      rows.map(r => "<tr>" + keys.map(k => `<td>${r[k] ?? ""}</td>`).join("") + "</tr>").join("") + "</tbody></table>";
  },
  flash(msg, err) {
    const bar = document.getElementById("flash-bar");
    if (!bar) { alert(msg); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!err);
    bar.textContent = String(msg && msg.message ? msg.message : msg);
  },
  // Tc90 门闩同源面板：五页（硫变→冷却→均匀→动平衡→硫化签）共用一份渲染，
  // 未过批只渲染 warn 红徽，绝不产出“可冷/可测”假绿。
  async renderTc90Gate(el) {
    if (!el) return;
    let snap;
    try { snap = await this.get("/api/gate/snapshot"); }
    catch (e) { el.textContent = e.message || String(e); return; }
    const gate = snap.gate || { tc90_gates: [], threshold_s: null };
    const gates = gate.tc90_gates || [];
    const head = `<p class="muted">Tc90 门槛：${gate.threshold_s ?? "?"}s · 最新读点判定（同源）</p>`;
    if (!gates.length) {
      el.innerHTML = head + '<p class="muted">尚无硫变读点，冷却徽不亮</p>';
      return;
    }
    el.innerHTML = head + "<table><thead><tr>" +
      "<th>批号</th><th>Tc90(s)</th><th>门槛态</th><th>冷却徽</th><th>判定</th>" +
      "</tr></thead><tbody>" +
      gates.map(g => {
        const passed = !!g.passed;
        const stateChip = passed
          ? '<span class="chip ok">过关</span>'
          : '<span class="chip warn">未过</span>';
        const coolChip = passed
          ? '<span class="chip ok">可冷</span>'
          : '<span class="chip warn">冷却徽不亮</span>';
        return "<tr>" +
          `<td>${g.batch_no ?? ""}</td>` +
          `<td>${g.tc90_s ?? ""}</td>` +
          `<td>${stateChip}</td>` +
          `<td>${coolChip}</td>` +
          `<td class="muted">${g.reason ?? ""}</td>` +
          "</tr>";
      }).join("") + "</tbody></table>";
  },
  // 某批的均匀依赖区齐套对账（冷却集合/均匀/动平衡三态），同样只认真门闩。
  async renderDependency(el, batchNo) {
    if (!el || !batchNo) return;
    try {
      const dep = await this.get("/api/gate/dependency?batch_no=" + encodeURIComponent(batchNo));
      const row = (label, ok, okText, noText) =>
        `<div class="chip ${ok ? "ok" : "warn"}">${label}: ${ok ? okText : noText}</div>`;
      el.innerHTML =
        row("可冷", dep.coolable, "是", "否·门槛未过") +
        row("均匀性测", dep.uniformity_allowed, "可测", "阻断·冷却集合空") +
        row("动平衡", dep.balance_allowed, "可挂", "阻断·未齐套") +
        (dep.blockers && dep.blockers.length
          ? "<br/><span class=\"muted\">" + dep.blockers.join("；") + "</span>"
          : '');
    } catch (e) { el.textContent = e.message || String(e); }
  }
};
TC.wireChrome();
