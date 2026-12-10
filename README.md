# 预写重放台（cc-walrepro-lab）

系统与存储 · 预写日志崩溃重放。主链是库实例、WAL 段、检查点、撕裂页、崩溃重放、复原校验、升正放行。

## 登录

- 地址：http://127.0.0.1:15200/login
- 值班写口：admin / admin123
- 只读观察：observer / admin123

## 页面

库实例册 → WAL段装载 → 检查点钉 → 撕裂页探测 → 崩溃重放 → 复原校验 → 升正放行

右侧琥珀抽屉切换七个页面，不是左侧轨，也不是底栏。

## 试档

`backend/fixtures` 里有一致段、撕裂页、截断段、校验坏、日志号缺口、检查点越界和错误段头标记。段标记是 `WAL1`。

## 页宽封锁

重放进行中禁止改页宽，库实例册、崩溃重放、WAL 段装载三面同挂一道锁：

- 崩溃重放进入「重放中」即冻结该实例的影子页宽（`crash_replay.page_bytes_frozen`），重放中的新页宽不得顶替现行页宽。
- 页宽唯一写口 `POST /api/page-width/change`：重放中统一回 `409 replay_active`；段装载写口夹带 `page_bytes/page_size/new_page_bytes` 同样拒收，装载详情不会把中途改宽误标成可继续齐套。
- 两名值班并发抢改同一库页宽时，进程内按实例串行，重放中双双拒收，逐笔留痕在 `page_width_change` 台账。
- 重放落到「已重放/待验/通过/未过/阻塞」后三面才同时放行新页宽；三面页宽抽屉（`GET /api/page-width/view`）读同一份口径，重放中徽与已改页宽徽互斥，不会双边并呈。
- 联读 `/api/gate/snapshot` 的 `page_width_freeze`、`segment_guards` 与 `/api/gate/triage` 的「页宽封锁/装载冻结」阻断项一起暴露封锁状态，不靠前端自觉。

## 本地

```powershell
cd backend
$env:PYTHONPATH = (Get-Location).Path
$env:WALREPRO_DATA = "$pwd\..\data"
python -m pytest ..\tests -q
```

## 容器

```powershell
docker compose up -d --build
```

端口 15200。技术栈是 Starlette + Uvicorn，多 HTML 真翻页，SQLite。
