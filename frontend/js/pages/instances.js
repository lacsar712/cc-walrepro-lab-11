/* 预写重放台 · 库实例册 */
(function () {
  const api = "/api/instances";
  const title = "库实例册";
  let drawer = null;
  async function refresh() {
    const rows = await WR.get(api);
    const items = rows.items || [];
    WR.renderTableRich(
      document.getElementById("data-table"),
      items,
      ["id", "status", "inst_code", "engine_name", "page_bytes", "brief"],
      {
        status: (v) => WR.chipForStatus(v),
        page_bytes: (v, row) => {
          // 现行页宽与重放锁同列展示，重放中的影子页宽不顶替现行值。
          const lock = row.replay_running_lock
            ? " " + WR.lockChip(true, "运行中锁")
            : "";
          return String(v) + lock;
        },
      }
    );
    const sum = await WR.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }
  function bind() {
    WR.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => WR.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await WR.post(api, body);
        WR.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
        if (drawer && drawer.reload) await drawer.reload().catch(() => {});
      } catch (ex) { WR.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await WR.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        WR.renderReadiness(document.getElementById("readiness-box"), out.readiness);
        renderFreeze(out);
      } catch (ex) { WR.flash(ex, true); }
    };
  }
  function renderFreeze(snap) {
    const freeze = snap.page_width_freeze;
    const box = document.getElementById("readiness-box");
    if (!freeze || !box) return;
    const html = freeze.checks.map((c) =>
      '<div class="chip ' + (c.locked ? "lock" : "ok") + '">' + c.title + "：" +
      (c.locked ? "运行中锁·禁止改页宽" : "可写") + '</div> <span class="muted">' + c.detail + "</span><br/>"
    ).join("");
    box.insertAdjacentHTML("beforeend", "<p>页宽封锁：</p>" + html);
  }
  function start() {
    bind();
    drawer = WR.PageWidthDrawer.mount("page-width-drawer", { defaultInst: "ORD-01" });
    setTimeout(async () => {
      try { await WR.boot(title); await refresh(); }
      catch (e) { WR.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
