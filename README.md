# 奶酪成熟窖 · cc-cheesecave-lab

其他垂类 · 奶酪成熟窖（从零新建，禁同皮换骨）。

- 端口：**14100**
- 栈：starlette
- 导航壳：bottom / 主题 cream
- 主链：鲜奶收罐 → 凝乳切割 → 压榨成型 → 盐渍 → 上架入窖 → 翻转巡检 → 成熟终点 → 出窖封箱
- 登录：`dispatcher` / `cheesecave`；`observer` / `cheesecave`
- 禁同骨：扣留匣/铅封/放行证/F0/渥堆/轧染
- 15 切口：`题库/cheesecave_15切口规划_20261204.md`

```powershell
cd claude-workspace/scripts
python _smoke_lab_access.py --dir ..\cc-cheesecave-lab --keep-up
```

## cheesecave-05 拆签（母签拆分痕）切口

洛林把一张 `crate_seal` 母签拆成两张子签：**子签集合与母签拆分痕 `crate_split_mark` 必须同一事务落账；缺拆痕则子签正式数零增**。甲路径缺痕整笔回滚（`SPLIT_MARK_MISSING`）；乙路径先写 `crate_split_intent` 快照并沉 `split_ledger` 旁路账册（正式零改），升正后出厂改读子签集合、母签降 `已拆归档` 只读。同母双抢由 `BEGIN IMMEDIATE` + 事务内复核 + 部分唯一索引 `ux_crate_split_mark_mother_done` 裁决，仅一路成功（`SPLIT_RACE_CONFLICT` / `SPLIT_ALREADY_SPLIT`）。

- 唯一领域口径：`backend/services/split_core.py`（拆签/意向/升正/修复/`reconcile()`/`factory_release()`）
- 三读面同源、禁止单点救齐三红：`crates_svc.split_summary`、`racks_svc.release_view`、`cave_gate.snapshot/factory_release` 均消费 `split_core.reconcile()`
- 前端诚实 UI：`frontend/crates.html` + `js/pages/crates.js`（拆签卡、仅 `complete===true` 才 100% 绿的进度条、缺痕码渲染）、`frontend/split_appendix.html` + `js/pages/split_appendix.js`（母子对照附页）、`frontend/racks.html` + `js/pages/racks.js`（窖位出厂灯）；`frontend/brines.*` 无任何拆分徽/接口
- 账号：`lorraine` / `cheesecave`（dispatcher，洛林操作席）；`observer` 只读
- TDD 红证：`_split_red_run.log`（实现前 `1 failed, 14 errors`，`No module named services.split_core`）
-  mandated 三测试文件（先红后绿）：
  ```bash
  PYTHONPATH=backend /tmp/ccvenv/bin/python -m pytest \
    tests/test_cave_split_alpha.py tests/test_cave_split_beta.py tests/test_cave_split_race.py -q
  # 15 passed
  /tmp/ccvenv/bin/python -m pytest tests/ -q   # 17 passed（含 test_main_chain / test_seed）
  ```
- 现场脚本（服务起在 14100，`CHEESECAVE_DATA` 指向数据目录）：
  ```bash
  /tmp/ccvenv/bin/python scripts/lorraine_split_race.py        # 洛林同母双请求抢拆 -> scripts/out/lorraine_race_report.json
  /tmp/ccvenv/bin/python scripts/walk_five_pages.py             # 木箱→窖位→盐渍→翻面→收奶 五页走查+乙路径演示 -> scripts/out/five_pages_report.json
  CHEESECAVE_DATA=/tmp/cc-cave-data /tmp/ccvenv/bin/python scripts/reconcile_split_ledger.py  # 五表跨表账实对账 -> scripts/out/reconcile_report.json
  ```
- 过关盯四项：① 失败拆签子签正式条不涨；② 详情保留缺痕码；③ 拆痕表无空行/无效行；④ 同母两席抢拆仅一路成功——均由 `tests/test_cave_split_*.py` 与上述脚本断言。
