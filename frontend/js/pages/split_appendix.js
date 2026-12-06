/* 奶酪成熟窖 · 母子拆痕复核附页
   数据全部来自 split_core.reconcile() / overview() 单一对账口径，
   与 crates_svc、racks_svc、cave_gate 三个读面同源——任何一处假绿都会在这里显红。 */
(function () {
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

  function stateChip(state) {
    if (state === "齐套") return '<span class="chip ok">齐套</span>';
    if (state === "意向待升正") return '<span class="chip warn">意向待升正</span>';
    if (state === "半拆") return '<span class="chip warn">半拆</span>';
    return '<span class="chip err">' + esc(state || "缺痕") + "</span>";
  }

  function renderCounts(rep) {
    const c = rep.counts || {};
    const cells = [
      ["母签总数", c.mothers_total], ["拆痕行数", c.marks_total],
      ["子签总数", c.children_total], ["正式子签", c.formal_children],
      ["孤儿子签（正式无拆痕）", c.orphan_children], ["空拆痕行", c.empty_marks],
      ["同母重拆痕", c.double_marks], ["拆痕缺子签", c.marks_missing_children],
      ["意向待升正", c.pending_intents], ["半拆/在途合计", c.half_open],
      ["拆签尝试", c.attempts_total]
    ];
    return `<div class="count-grid">` + cells.map(([k, v]) =>
      `<div class="count-cell"><b>${v ?? 0}</b><span>${k}</span></div>`).join("") + `</div>`;
  }

  function renderRows(rep) {
    const rows = rep.rows || [];
    if (!rows.length) return '<p class="muted">暂无拆签数据。</p>';
    return `<table><thead><tr>
        <th>母签 crate_no</th><th>母签状态</th><th>对账态</th><th>是否齐套</th>
        <th>母签拆分痕</th><th>子签集合</th><th>违规/状态码</th>
      </tr></thead><tbody>` +
      rows.map((r) => {
        const mark = r.mark;
        const markCell = mark
          ? `<span class="chip ok">${esc(mark.mark_code || "SPLIT_MARK_OK")}</span><br/><span class="tag-mother">${esc(mark.split_no || "")}</span><br/><span class="muted">路径 ${esc(mark.path || "-")} · ${esc(mark.status || "")}</span>`
          : '<span class="chip err">拆痕表无行（缺痕）</span>';
        const childCell = (r.children || []).length
          ? r.children.map((ch) => `<div class="tag-mother">${esc(ch.sub_crate_no || ch.code || "?")} ` +
              (ch.formal ? '<span class="chip ok">正式</span>' : '<span class="chip warn">意向</span>') +
              (ch.split_id ? ` <span class="muted">mark#${esc(ch.split_id)}</span>` : "") + "</div>").join("")
          : '<span class="muted">无子签行</span>';
        return `<tr>
          <td class="tag-mother">${esc(r.mother_crate_no || "-")}</td>
          <td>${esc(r.mother_status || "-")}</td>
          <td>${stateChip(r.state)}</td>
          <td>${r.complete ? '<span class="chip ok">齐套</span>' : '<span class="chip err">未齐套</span>'}</td>
          <td>${markCell}</td>
          <td>${childCell}</td>
          <td>${(r.codes || []).map(codeChip).join(" ")}</td>
        </tr>`;
      }).join("") + `</tbody></table>`;
  }

  function renderViolations(rep) {
    const vs = rep.violations || [];
    if (!vs.length) {
      return '<p><span class="chip ok">拆痕表无空行、无缺痕、无孤儿子签、无同母重拆——账实一致。</span></p>';
    }
    return `<table><thead><tr><th>级别</th><th>代码</th><th>母签/引用</th><th>说明</th></tr></thead><tbody>` +
      vs.map((v) => `<tr>
        <td><span class="chip ${v.severity === "warn" ? "warn" : "err"}">${esc(v.severity || "err")}</span></td>
        <td>${codeChip(v.code)}</td>
        <td class="tag-mother">${esc(v.mother_crate_no || v.ref || "")}${v.split_no ? "<br/>" + esc(v.split_no) : ""}</td>
        <td>${esc(v.detail || "")}</td>
      </tr>`).join("") + `</tbody></table>`;
  }

  function renderAttempts(overview) {
    const attempts = (overview && overview.attempts) || [];
    if (!attempts.length) return '<p class="muted">暂无拆签尝试记录。</p>';
    return `<table><thead><tr><th>尝试号</th><th>母签</th><th>路径</th><th>状态</th><th>缺痕码</th><th>操作人</th><th>时间</th></tr></thead><tbody>` +
      attempts.map((a) => `<tr>
        <td class="tag-mother">${esc(a.attempt_no)}</td>
        <td class="tag-mother">${esc(a.mother_crate_no)}</td>
        <td>${esc(a.path)}</td>
        <td>${a.status === "成功" || a.status === "已拆" ? '<span class="chip ok">' + esc(a.status) + '</span>'
          : '<span class="chip err">' + esc(a.status) + "</span>"}</td>
        <td>${a.reject_code ? codeChip(a.reject_code) : '<span class="muted">-</span>'}</td>
        <td>${esc(a.actor || "")}</td>
        <td class="muted">${esc(a.created_at || "")}</td>
      </tr>`).join("") + `</tbody></table>`;
  }

  function renderLedger(overview) {
    const ledger = (overview && overview.ledger) || [];
    if (!ledger.length) return '<p class="muted">旁路账册暂无事件。</p>';
    return `<table><thead><tr><th>账册号</th><th>事件</th><th>引用</th><th>母签</th><th>路径</th><th>操作人</th><th>载荷</th><th>时间</th></tr></thead><tbody>` +
      ledger.slice(0, 50).map((l) => `<tr>
        <td class="tag-mother">${esc(l.entry_no)}</td>
        <td>${codeChip(l.event)}</td>
        <td class="tag-mother">${esc(l.ref_no || "")}</td>
        <td class="tag-mother">${esc(l.mother_crate_no || "")}</td>
        <td>${esc(l.path || "")}</td>
        <td>${esc(l.actor || "")}</td>
        <td class="mono" style="max-width:360px">${esc(l.payload || "")}</td>
        <td class="muted">${esc(l.created_at || "")}</td>
      </tr>`).join("") + `</tbody></table>`;
  }

  async function load() {
    const [recR, ovR] = await Promise.all([
      CC.get("/api/crates/split/reconcile"),
      CC.get("/api/crates/split/overview").catch(() => ({ overview: {} }))
    ]);
    const rep = recR.reconcile;
    const overview = ovR.overview || {};

    const verdict = document.getElementById("appendix-verdict");
    if (rep.green) {
      verdict.innerHTML = `<div class="verdict-banner ok">✅ 对账通过：母签拆痕与子签集合同事务齐全，无空行/无孤儿/无重拆；所有读面（木箱签发、窖位、出厂门）同源显示齐套可出厂。</div>`;
    } else {
      const codes = (rep.violations || []).map((v) => v.code).join("、");
      verdict.innerHTML = `<div class="verdict-banner err">⛔ 账实不平：禁止把半拆/缺痕刷成齐套。阻断码：${esc(codes || "见明细")}。` +
        `<div class="reject-reason">盯四项：① 失败拆签子签正式条零增；② 详情保留缺痕码 SPLIT_MARK_MISSING；③ 拆痕表无空行/无效行；④ 同母双抢仅一路成功（SPLIT_RACE_CONFLICT）。</div></div>`;
    }
    document.getElementById("appendix-counts").innerHTML = renderCounts(rep);
    document.getElementById("appendix-rows").innerHTML = renderRows(rep);
    document.getElementById("appendix-violations").innerHTML = renderViolations(rep);
    document.getElementById("appendix-attempts").innerHTML = renderAttempts(overview);
    document.getElementById("appendix-ledger").innerHTML = renderLedger(overview);
  }

  function start() {
    CC.wireChrome();
    const btn = document.getElementById("btn-appendix-refresh");
    if (btn) btn.onclick = () => load().catch((e) => CC.flash(e, true));
    setTimeout(async () => {
      try { await CC.boot("母子拆痕复核附页"); await load(); }
      catch (e) { CC.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
