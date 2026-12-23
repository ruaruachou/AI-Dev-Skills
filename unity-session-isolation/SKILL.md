---
name: unity-session-isolation
description: 在 Unity 多会话并行开发、用户正在 Play 试玩、需要隔离编译或保护本机存档和调参时使用。按需分配最多三个真实工程副本，在副本中改动和验证，进入后台队列，等主工程退出 Play 后自动核对、备份、合并、导入和编译。适用于 Unity 开发、修复、调参、测试、构建和副本清理。
---

# Unity 多会话隔离开发

用户独占主工程和 Game 窗口。主工程可只读检查，禁止切焦点、切场景、改设置、按暂停或停止 Play。除已审核的合并队列在用户结束试玩后自动导入和编译外，禁止主动刷新或重编译主工程。只读分析和纯文档任务无需副本。任何可能触发导入的改动都先取得副本。脚本不安装主工程插件，不改编辑器全局偏好。

## 1. 申请自己的位置

定位实际包含 `Assets`、`Packages` 和 `ProjectSettings` 的主工程。使用 Python 3.10+ 和本 Skill 同目录下的脚本。以下 PowerShell 示例假设当前目录是主工程，用实际绝对路径替换变量也可以。

```powershell
$main = (Resolve-Path -LiteralPath '.').Path
$homeDir = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
$tool = Join-Path $homeDir 'skills/unity-session-isolation/scripts/unity_sessions.py'
$python = 'python'
$bundled = Join-Path $HOME '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
if (Test-Path -LiteralPath $bundled) { $python = $bundled }
& $python -B $tool status --project $main
$result = & $python -B $tool acquire --project $main
if ($LASTEXITCODE -ne 0) { throw $result }
$lease = $result | ConvertFrom-Json
$copy = $lease.project
$copy
```

- 所有管理命令的 `--project` 指主工程。所有编辑、编译、Unity CLI、测试、构建、截图和调试命令必须显式指向返回的 `project`。核对实际进程路径，不能依赖默认活动实例。优先使用无窗口离线测试或批处理。
- 自动读取 `CODEX_THREAD_ID`。缺少时生成并保存一个本会话独有的 UUID，每条命令都传同一个 `--session <UUID>`。不要用进程号或共享固定值。子任务由同一会话协调路径和写入，避免重复申请。
- 同一会话重复申请复用已有副本。每个主工程只有同级 `<项目>_ForAI0` 到 `<项目>_ForAI2` 三个位置。已满时等待或继续只读工作。禁止清理其他会话、创建第四份或回到主工程开发。
- 每次新分配使用随机子目录。只有三个源目录被实体复制。不要链接、硬链接或共享可写目录。链接和工程外的本地包需先安全隔离。保留槽位标志、`base.json` 和 `base.zip`，它们保存初始基线。大项目先检查可用空间，给每份源文件、基线和独立 Library 都留出空间。

## 2. 在副本开发和验证

1. 启动前检查项目里的保存、调参和测试入口。脚本为副本设置独有的 Company Name 和 Product Name，在 Windows 桌面上区分常规 `Application.persistentDataPath` 和 PlayerPrefs。副本路径也独立。不要改掉隔离身份。确认项目的实际存储实现，特别是其他平台。
2. 检查写死的路径、EditorPrefs、命令行参数、共享数据库、端口、云存档、联机账号和外部表格。为这些入口使用会话专用目录、键前缀、测试数据或本地替身。不能确认隔离时停用相应写入，不要用用户数据做实验。主工程的真实存档、手调草稿和偏好不参与同步。
3. 在副本完成任务和回归。核对测试脚本是否偷偷回到主目录。将产出放在副本和主工程以外。副本中的场景、脚本、配置、SO 及其 `.meta` 都可能被合并。仅保留本次需要交付的变更，剔除自动改写、调参残留和测试夹具。不要将未确认的调参值带回主工程。
4. 停止并关闭自己启动的副本，避免导入途中变更。不要关闭用户的 Unity。不要提交或上传副本目录、同级 `.<项目>.ai-sessions`、本地快照、日志和备份。

## 3. 审核并排队

```powershell
$raw = & $python -B $tool plan --project $main
if ($LASTEXITCODE -ne 0) { throw $raw }
$plan = $raw | ConvertFrom-Json
$plan.changes
$plan.conflicts
```

逐个检查任务范围、代码、资产和对应的 `.meta` 文件。对照基线和主工程审查差异。不要把获取摘要和排队合成未经审核的一步。若没有变化，关闭并释放副本即可。发生未解决的冲突时，保留所有版本，禁止覆盖。

确认副本关闭，测试输出已移走后执行以下命令。若计划包含删除，先确认删除符合任务，再加 `--allow-delete`。

```powershell
& $python -B $tool queue --project $main --plan $plan.digest
if ($LASTEXITCODE -ne 0) { throw '检查任务状态和计划，不要直接覆盖' }
& $python -B $tool status --project $main
```

- `queue` 会保存计划和当前会话的副本身份，启动独立后台进程。核对 `queue` 中的任务编号与 `worker.fresh`，启动之初等几秒再查。若已经完成，查看 `recent`。确认排队后可以结束对话，不需要用户退出 Play 后再发消息。不要把排队称为已经合并。旧命令 `merge --wait` 仅供明确要求前台同步等待时使用。
- Play、暂停、编译、重载、场景未保存或状态未知时持续等待，没有 30 分钟时限。脚本两次确认主工程空闲或关闭后才重新审查并写回。每批有独立的 `.<项目>.ai-sessions/backups/` 备份。文件分别原子替换，跨文件没有全局事务。合并中不要重新进入 Play。
- Unity 保持打开时，主线程再检查 Play、场景、Prefab 和编译状态，安全时刷新资产，Unity 按需编译。用编译回执和 Console 的新状态复核，成功后释放干净副本。若整个编辑器已关闭，只写回并验证文件，等下次打开工程导入，不自动启动编辑器。缺少 CLI 时，只在确认所有 Unity 编辑器关闭且无残留锁时合并。
- 任务在本机持久保存。队列清空后后台进程自行退出。没有开机自启。断电、注销或异常退出后，若有待处理任务且心跳确实失效，执行 `resume --project <主工程>` 并重查状态。恢复沿用原计划，不接受新摘要。若要继续编辑，原会话先用 `cancel --project <主工程>` 取消尚在排队的任务。已进入写入阶段不能取消。

### 多个会话修改同一文件

默认拒绝同文件冲突。仅当两个已审核计划改动同一基线的 C# 源码且可明确分开时，允许提前检查组合。用另一个会话提供的已审计划摘要执行 `plan --peer <对方摘要>`，逐项审查 `alternatives` 中额外的差异。可重复传入 `--peer`。批准后，在本次 `queue` 命令保留相同的 `--peer` 参数并附加 `--review <返回的 review>`。只允许匹配审过的实际文件版本和组合结果，禁止自动接受新的差异、未知冲突或二进制替换。禁止接管活跃会话。

## 4. 检查结果

- `status` 显示待处理队列和最近五项结果。任务记录位于主工程同级的 `.<项目>.ai-sessions/queue/`，只保存在本机。不要提交或上传。
- `done` 表示已合并并回收。查看 `import_result` 区分编译已验证、无需重编译或 Unity 已关闭待下次导入。`review` 表示计划失效或有冲突，需要重新核对。`inspect_backup` 表示写入可能中断，先核对备份和实际文件，不能盲目重放。
- `import_failed` 表示文件已合并，导入或编译尚未验证通过。`merged_retained` 表示已写回，副本仍保留。核对任务详情与实际状态，排除问题后再清理。不要用重复合并解决编译错误。
- 无改动或人工完成验证后可用 `release --project <主工程>` 释放自己的干净副本。释放会删除此位置的副本和基线，保留外部备份和系统中的测试存档。下次分配使用新身份。
