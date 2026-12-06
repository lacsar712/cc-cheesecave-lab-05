/* 奶酪成熟窖 · 上架入窖（含 cheesecave-05 窖位出厂灯：读 split_core 同源对账，不自行刷绿） */
(function () {
  const api = "/api/racks";
  const title = "上架入窖";

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[c]));
  }

  function codeChip(code) {
    if (!code) return "";
    const tone = code === "SPLIT_MARK_OK" ? "ok"
      : (code.indexOf("PENDING") >= 0 || code.indexOf("INTENT") >= 0) ? "warn" : "err";
    return `<span class="chip ${tone}">${esc(code)}</span>`;
  }

  async function loadSplitView() {
    const box = document.getElementById("rack-split-view");
    if (!box) return;
    let data;
    try {
      data = await CC.get("/api/racks/release-view");
    } catch (e) {
      box.innerHTML = `<div class="reject-reason">出厂灯加载失败：${esc(e.message || e)}</div>`;
      return;
    }
    const items = data.items || [];
    if (!items.length) { box.innerHTML = '<p class="muted">暂无窖位。</p>'; return; }
    const red = items.filter((it) => it.factory_green === false && it.badge_tone === "err").length;
    const warn = items.filter((it) => it.badge_tone === "warn").length;
    let html = `<p class="muted">共 ${items.length} 个窖位：` +
      `<span class="chip ok">齐套可出厂 ${items.filter((it) => it.badge_tone === "ok").length}</span> ` +
      `<span class="chip warn">在途/半拆 ${warn}</span> ` +
      `<span class="chip err">缺痕禁出 ${red}</span></p>`;
    html += `<table><thead><tr><th>窖位</th><th>层架</th><th>窖位状态</th><th>仍挂母签</th><th>拆签态</th><th>出厂灯</th><th>码</th></tr></thead><tbody>` +
      items.map((it) => {
        const tone = it.badge_tone || "info";
        const mothers = (it.mother_tags || []).length
          ? it.mother_tags.map((m) => `<span class="tag-mother">${esc(m)}</span>`).join("<br/>")
          : '<span class="muted">未见母签链</span>';
        return `<tr>
          <td class="tag-mother">${esc(it.rack_no || "-")}</td>
          <td>${esc(it.shelf || "-")}</td>
          <td>${esc(it.status || "-")}</td>
          <td>${mothers}</td>
          <td>${esc(it.split_state || "-")}</td>
          <td><span class="chip ${tone}">${esc(it.badge_text || (it.factory_green ? "可出厂" : "禁止出厂"))}</span></td>
          <td>${(it.codes || []).map(codeChip).join(" ")}</td>
        </tr>`;
      }).join("") + `</tbody></table>`;
    box.innerHTML = html;
  }

  async function refresh() {
    const rows = await CC.get(api);
    CC.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "note"]);
    const sum = await CC.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    await loadSplitView();
  }
  function bind() {
    CC.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => CC.flash(e, true));
    const btnSplit = document.getElementById("btn-rack-split-refresh");
    if (btnSplit) btnSplit.onclick = () => loadSplitView().catch((e) => CC.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await CC.post(api, body);
        CC.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { CC.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await CC.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        CC.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { CC.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await CC.boot(title); await refresh(); }
      catch (e) { CC.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
