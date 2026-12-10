/* 预写重放台 · 崩溃重放 */
(function () {
  const api = "/api/replays";
  const title = "崩溃重放";
  let drawer = null;
  async function refresh() {
    const rows = await WR.get(api);
    const items = rows.items || [];
    WR.renderTableRich(
      document.getElementById("data-table"),
      items,
      ["id", "status", "replay_no", "replay_lock", "badges", "frozen_page_bytes", "current_page_bytes", "brief"],
      {
        status: (v) => WR.chipForStatus(v),
        replay_lock: (v, row) => row.replay_running_lock
          ? WR.lockChip(true, "运行中锁")
          : WR.lockChip(false, "锁已落"),
        badges: (v) => WR.badgeChips(v),
        frozen_page_bytes: (v) => v === null || v === undefined ? '<span class="muted">—</span>' : String(v),
        current_page_bytes: (v, row) => {
          const view = row.page_width_view || {};
          return view.page_bytes === undefined ? '<span class="muted">—</span>' : String(view.page_bytes);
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
      } catch (ex) { WR.flash(ex, true); }
    };

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const body = { hex: document.getElementById("probe-hex").value.trim() };

        const out = await WR.post("/api/wal/replay", body);
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { WR.flash(ex, true); }
    };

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
