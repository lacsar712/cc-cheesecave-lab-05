/* 奶酪成熟窖 · 出窖封箱（含 cheesecave-05 拆签签发：甲同事务 / 乙意向升正 / 缺痕码 / 母子对账） */
(function () {
  const api = "/api/crates";
  const title = "出窖封箱";

  /* 拆签域需要保留 HTTP 状态与业务 code（409 SPLIT_MARK_MISSING / SPLIT_RACE_CONFLICT），
     不能用 CC.post——它只抛 message、丢掉 code。 */
  async function splitCall(method, url, body) {
    const opts = { method, credentials: "same-origin", headers: CC.headers() };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body || {});
    }
    const r = await fetch(url, opts);
    const data = await r.json().catch(() => ({}));
    return { status: r.status, ok: r.ok, data };
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[c]));
  }

  /* 进度条诚实状态机：只有 detail.complete === true（拆痕齐、子签正式 linked）才允许 100% 绿。 */
  function setProgress(percent, tone, text, state) {
    const bar = document.getElementById("split-progress-bar");
    const box = document.getElementById("split-progress");
    const txt = document.getElementById("split-progress-text");
    if (!bar) return;
    bar.style.width = Math.max(0, Math.min(100, percent)) + "%";
    bar.className = "split-progress-bar" + (tone ? " " + tone : "");
    if (box) box.dataset.state = state || tone || "idle";
    if (txt) txt.textContent = text;
  }

  function renderVerdict(tone, html) {
    const box = document.getElementById("split-verdict");
    if (!box) return;
    box.innerHTML = html ? `<div class="verdict-banner ${tone}">${html}</div>` : "";
  }

  function codeChip(code) {
    if (!code) return "";
    const tone = (code === "SPLIT_MARK_OK") ? "ok"
      : (code.indexOf("PENDING") >= 0 || code.indexOf("INTENT") >= 0) ? "warn" : "err";
    return `<span class="chip ${tone}">${esc(code)}</span>`;
  }

  /* 依据详情对象（split_core._mark_detail/_intent_detail/_attempt_detail 的统一形状）刷新进度。 */
  function paintDetail(detail) {
    const out = document.getElementById("split-detail-out");
    if (out) out.textContent = JSON.stringify(detail, null, 2);
    const codes = detail.codes || [];
    const rejectCode = detail.reject_code || (detail.mark && detail.mark.reject_code) || "";
    const rejectZh = detail.reject_reason_zh || detail.reject_reason || "";

    if (detail.complete === true) {
      const m = detail.mark || {};
      setProgress(100, "ok",
        `拆签齐套：拆痕 ${m.mark_code || "SPLIT_MARK_OK"}（路径 ${m.path || detail.path || "-"}），` +
        `${(detail.children || []).length} 张子签全部正式挂接，母签已降只读归档。`);
      renderVerdict("ok", `✅ 母子齐套 · 可出厂改读子签集合　${codeChip(m.mark_code || "SPLIT_MARK_OK")}`);
      return;
    }
    if (rejectCode === "SPLIT_MARK_MISSING" || codes.indexOf("SPLIT_MARK_MISSING") >= 0) {
      /* 甲路径缺拆痕：整笔回滚，子签正式零增——进度条只给红色低水位，绝不刷齐套。 */
      setProgress(18, "err",
        `缺拆痕拒因 ${rejectCode || "SPLIT_MARK_MISSING"}：${rejectZh || "母签拆分痕未落，甲路径整笔回滚，子签正式数零增。"}`);
      renderVerdict("err",
        `⛔ 缺痕拒（SPLIT_MARK_MISSING）：${esc(rejectZh || "子签集合与母签拆痕必须同事务；拆痕缺失，整笔回滚。")} ` +
        codeChip("SPLIT_MARK_MISSING"));
      return;
    }
    if (codes.indexOf("SPLIT_RACE_CONFLICT") >= 0 || codes.indexOf("SPLIT_ALREADY_SPLIT") >= 0
        || rejectCode === "SPLIT_RACE_CONFLICT" || rejectCode === "SPLIT_ALREADY_SPLIT") {
      setProgress(18, "err", `抢拆冲突 ${rejectCode || "SPLIT_RACE_CONFLICT"}：同一母签仅一路成功，本请求未写入任何拆痕/子签。`);
      renderVerdict("err", `⛔ 并发抢拆冲突：${esc(rejectCode || "SPLIT_RACE_CONFLICT")}（同一母签两席抢拆只许一路成功）`);
      return;
    }
    if (codes.indexOf("SPLIT_INTENT_PENDING") >= 0 || detail.status === "意向") {
      setProgress(50, "warn",
        "乙路径意向已写入快照表并沉旁路账册；正式表零改、子签 formal=0，等待升正定档后才转齐套。");
      renderVerdict("warn", `🟠 意向在途 · 正式零改 · 待升正　${codeChip("SPLIT_INTENT_PENDING")}`);
      return;
    }
    /* 其它未齐（半拆/缺痕/失败尝试）一律红色，不得显示完成。 */
    setProgress(12, "err", `拆签未齐套：${codes.join("、") || rejectCode || "未知状态"}`);
    renderVerdict("err", `⛔ 拆签未齐套：${esc(codes.join("、") || rejectCode || "详情见 JSON")}`);
  }

  function stateChip(state) {
    const tone = state === "齐套" ? "ok"
      : (state === "意向待升正" || state === "半拆") ? "warn" : "err";
    return `<span class="chip ${tone}">${esc(state || "-")}</span>`;
  }

  async function loadReconcile() {
    const box = document.getElementById("split-reconcile-box");
    let rep;
    try {
      const r = await splitCall("GET", "/api/crates/split/reconcile");
      if (!r.ok) throw new Error((r.data && r.data.error) || ("HTTP " + r.status));
      rep = r.data.reconcile;
    } catch (e) {
      if (box) box.innerHTML = `<div class="reject-reason">对账加载失败：${esc(e.message || e)}</div>`;
      return;
    }
    if (!rep) return;
    const c = rep.counts || {};
    const cells = [
      ["母签", c.mothers_total], ["拆痕行", c.marks_total], ["子签总数", c.children_total],
      ["正式子签", c.formal_children], ["孤儿子签", c.orphan_children], ["空/重拆痕", (c.empty_marks || 0) + (c.double_marks || 0)],
      ["缺痕子签不足", c.marks_missing_children], ["意向待升正", c.pending_intents],
      ["半拆在途", c.half_open], ["失败/冲突尝试", c.attempts_total]
    ];
    let html = `<div class="card-head" style="margin-top:10px">
        <h3 style="margin:0">母子拆痕跨表对账 ${rep.green ? '<span class="chip ok">账实齐套 green</span>' : '<span class="chip err">账实不平 red</span>'}</h3>
        <span class="muted">${esc(rep.generated_at || "")}</span>
      </div>`;
    html += `<div class="count-grid">` + cells.map(([k, v]) =>
      `<div class="count-cell"><b>${v ?? 0}</b><span>${k}</span></div>`).join("") + `</div>`;

    if ((rep.violations || []).length) {
      html += `<div class="reject-reason"><b>缺痕/违规码（${rep.violations.length}）：</b><ul style="margin:6px 0 0;padding-left:18px">` +
        rep.violations.map((v) => `<li>${codeChip(v.code)} <span class="tag-mother">${esc(v.mother_crate_no || v.ref || "")}</span> ${esc(v.detail || "")}</li>`).join("") +
        `</ul></div>`;
    } else {
      html += `<p><span class="chip ok">无缺痕 / 无孤儿 / 无空行 / 无重拆</span></p>`;
    }

    const rows = rep.rows || [];
    if (rows.length) {
      html += `<table><thead><tr><th>母签号</th><th>母签状态</th><th>对账态</th><th>齐套</th><th>拆痕</th><th>子签</th><th>码</th></tr></thead><tbody>` +
        rows.map((r) => `<tr>
          <td class="tag-mother">${esc(r.mother_crate_no || "-")}</td>
          <td>${esc(r.mother_status || "-")}</td>
          <td>${stateChip(r.state)}</td>
          <td>${r.complete ? '<span class="chip ok">是</span>' : '<span class="chip err">否</span>'}</td>
          <td>${r.mark ? esc(r.mark.mark_code || r.mark.status || "已拆") : '<span class="chip err">无拆痕</span>'}</td>
          <td>${(r.children || []).map((ch) => esc(ch.sub_crate_no || ch.code || "?") + (ch.formal ? "(正)" : "(意)")).join("<br/>") || "-"}</td>
          <td>${(r.codes || []).map(codeChip).join(" ")}</td>
        </tr>`).join("") + `</tbody></table>`;
    }
    if (box) box.innerHTML = html;

    /* 对账为红且当前进度条尚处于 idle 时，把顶部进度如实压到红色低水位。 */
    if (!rep.green) {
      const cur = document.getElementById("split-progress");
      if (cur && cur.dataset.state === "idle") {
        setProgress(10, "err", "对账发现缺痕/孤儿/半拆：存在「子签有、拆痕无」，进度不得显示齐套。");
        renderVerdict("err", `⛔ 母子对账未齐套：${(rep.violations || []).map((v) => v.code).join("、") || "见下表"}`);
      }
    }
  }

  async function refresh() {
    const rows = await CC.get(api);
    CC.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "note"]);
    const sum = await CC.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    await loadReconcile();
  }

  function bindSplit() {
    const form = document.getElementById("split-form");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(form);
        const motherRef = (fd.get("mother_ref") || "").trim();
        const c1 = (fd.get("child_code_1") || "").trim();
        const c2 = (fd.get("child_code_2") || "").trim();
        const path = fd.get("path") === "beta" ? "beta" : "alpha";
        if (!motherRef) { CC.flash("请填写母签 crate_no / id", true); return; }
        const childCodes = [c1, c2].filter(Boolean);
        const body = { mother_ref: motherRef };
        if (childCodes.length) body.child_codes = childCodes;

        setProgress(35, "warn", path === "alpha" ? "甲路径：开启 IMMEDIATE 事务，同写子签集合与母签拆痕…" : "乙路径：写入意向快照表并沉旁路账册…");
        renderVerdict("", "");
        try {
          if (path === "alpha") {
            const r = await splitCall("POST", "/api/crates/split", body);
            if (!r.ok) {
              if (r.data && r.data.code) {
                /* 失败也拉取该母签的尝试详情，留下缺痕码与拒因。 */
                try {
                  const d = await splitCall("GET", "/api/crates/split/detail?ref=" + encodeURIComponent(motherRef));
                  if (d.ok && d.data.detail) paintDetail(d.data.detail);
                  else paintDetail({ complete: false, reject_code: r.data.code, codes: [r.data.code], reject_reason_zh: r.data.error });
                } catch (_) {
                  paintDetail({ complete: false, reject_code: r.data.code, codes: [r.data.code], reject_reason_zh: r.data.error });
                }
              } else {
                throw new Error((r.data && r.data.error) || ("HTTP " + r.status));
              }
            } else {
              paintDetail(r.data.split);
              CC.flash("甲路径拆签成功：子签与拆痕同事务落账", false);
              form.reset();
            }
          } else {
            const r = await splitCall("POST", "/api/crates/split/intent", body);
            if (!r.ok) throw new Error((r.data && r.data.error) || ("HTTP " + r.status));
            paintDetail(r.data.intent);
            document.getElementById("promote-ref").value = r.data.intent.intent_no || "";
            CC.flash("乙路径意向已沉快照/账册：正式零改，可填意向号升正", false);
          }
          await refresh();
        } catch (ex) {
          setProgress(12, "err", "拆签请求失败：" + (ex.message || ex));
          renderVerdict("err", "⛔ " + esc(ex.message || ex));
          CC.flash(ex, true);
          await loadReconcile();
        }
      });
    }

    const btnPromote = document.getElementById("btn-promote");
    if (btnPromote) {
      btnPromote.addEventListener("click", async () => {
        const ref = (document.getElementById("promote-ref").value || "").trim();
        if (!ref) { CC.flash("请填写 INT- 意向号", true); return; }
        setProgress(70, "warn", "升正：事务内复核意向快照，子签转正式并补母签拆痕…");
        try {
          const r = await splitCall("POST", "/api/crates/split/promote", { intent_no: ref });
          if (!r.ok) throw new Error((r.data && r.data.error) || ("HTTP " + r.status));
          paintDetail(r.data.split);
          CC.flash("乙路径已升正定档：出厂改读子签集合，母签只读归档", false);
          await refresh();
        } catch (ex) {
          setProgress(12, "err", "升正失败：" + (ex.message || ex));
          renderVerdict("err", "⛔ 升正被拒（缺痕码仍留痕）：" + esc(ex.message || ex));
          CC.flash(ex, true);
          await loadReconcile();
        }
      });
    }

    const btnDetail = document.getElementById("btn-split-detail");
    if (btnDetail) {
      btnDetail.addEventListener("click", async () => {
        const ref = (document.getElementById("detail-ref").value || "").trim();
        if (!ref) { CC.flash("请填写要查的 ref（SPLIT-/ATT-/INT-/母签号）", true); return; }
        try {
          const r = await splitCall("GET", "/api/crates/split/detail?ref=" + encodeURIComponent(ref));
          if (!r.ok) throw new Error((r.data && r.data.error) || ("HTTP " + r.status));
          paintDetail(r.data.detail);
        } catch (ex) { CC.flash(ex, true); }
      });
    }

    const btnRec = document.getElementById("btn-split-reconcile");
    if (btnRec) btnRec.addEventListener("click", () => loadReconcile().catch((e) => CC.flash(e, true)));
  }

  function bind() {
    CC.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => CC.flash(e, true));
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
    bindSplit();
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
