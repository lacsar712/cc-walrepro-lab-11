/* 预写重放台 · WAL段装载 */
(function () {
  const api = "/api/segments";
  const title = "WAL段装载";
  let drawer = null;
  async function refresh() {
    const rows = await WR.get(api);
    const items = rows.items || [];
    WR.renderTableRich(
      document.getElementById("data-table"),
      items,
      ["id", "status", "seg_no", "inst_code", "page_width_lock", "readiness", "brief"],
      {
        status: (v) => WR.chipForStatus(v),
        page_width_lock: (v, row) => {
          const guard = row.readiness_guard || {};
          return guard.locked ? WR.lockChip(true, "运行中锁") : WR.lockChip(false, "未上锁");
        },
        readiness: (v, row) => {
          const guard = row.readiness_guard || {};
          // 重放中的段：详情不得虚报可继续齐套。
          if (guard.locked) return '<span class="chip warn">阻断·拒收新页宽</span>';
          return '<span class="chip ok">可继续</span>';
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
        const guardBox = document.getElementById("detail-out");
        if (guardBox && out.segment_guards) {
          guardBox.textContent = JSON.stringify(out.segment_guards, null, 2);
        }
      } catch (ex) { WR.flash(ex, true); }
    };

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const body = { hex: document.getElementById("probe-hex").value.trim() };

        const out = await WR.post("/api/wal/parse", body);
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { WR.flash(ex, true); }
    };

    const bd = document.getElementById("btn-detail");
    if (bd) bd.onclick = async () => {
      try {
        const segNo = document.getElementById("detail-seg").value.trim();
        if (!segNo) { WR.flash("先填段号", true); return; }
        const out = await WR.get("/api/segments/loading-detail?seg_no=" + encodeURIComponent(segNo));
        document.getElementById("detail-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { WR.flash(ex, true); }
    };

    WR.get("/api/wal/layout").then((data) => {
      const box = document.getElementById("layout-box");
      if (box) box.textContent = (data.notes || []).join("\n");
    }).catch((err) => WR.flash(err, true));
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
