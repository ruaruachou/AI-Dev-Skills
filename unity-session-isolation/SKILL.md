---
name: unity-session-isolation
description: 在 Unity 多会话并行开发、用户正在 Play 试玩、需要隔离编译或保护本机存档和调参时使用。按需分配最多三个真实工程副本，在副本中改动和验证，等主工程退出 Play 后核对冲突、备份并合并。适用于 Unity 开发、修复、调参、测试、构建和副本清理。
---

# Unity 多会话隔离开发

用户独占主工程和 Game 窗口。主工程可只读检查，禁止主动切焦点、刷新、重编译、切场景、改设置、按暂停或停止 Play。只读分析和纯文档任务无需副本。任何可能触发导入的改动都先取得副本。脚本不安装主工程插件，不改编辑器全局偏好。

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

## 3. 等用户退出 Play 后再合并

```powershell
$raw = & $python -B $tool plan --project $main
if ($LASTEXITCODE -ne 0) { throw $raw }
$plan = $raw | ConvertFrom-Json
$plan.changes
$plan.conflicts
```

逐项查看内容，结合基线、当前主工程和副本检查。仅同意本次任务内的文件。不要把获取摘要和合并串成无审查的一步。没有变化可直接释放。发生冲突则整批停止，保留双方版本，禁止强行覆盖。

核对通过后才运行下面的命令。涉及删除时逐项确认符合任务，再显式加 `--allow-delete`。

```powershell
& $python -B $tool merge --project $main --plan $plan.digest --wait 1800
```

- 这是一次前台等待，最长 1800 秒。让命令继续运行，按需轮询。等待不占用其他会话的管理锁。主工程仍在 Play、暂停、编译、重载、场景脏或状态未知时，不执行合并。仅确认编辑器空闲且场景已保存或工程已关闭才继续。没有 Unity CLI 时需能确认所有 Unity 编辑器已关闭。禁止删锁文件或伪造状态。
- 等待后重新检查内容、冲突与计划摘要，写入前再次查询状态。只处理审核过的增量，副本身份会还原。备份和写入日志位于主工程同级的 `.<项目>.ai-sessions/backups/`。单文件原子替换，跨文件没有全局事务。发生中断检查日志和实际文件，避免覆盖更新的用户改动。
- 返回错误、超时或会话结束不代表已经合并。保留副本，重新检查 `status` 和 `plan`，按需重新等待，向用户说明待合并状态。没有常驻后台服务。禁止为完成任务而停止用户试玩。

## 4. 核对并释放

合并成功后再次执行 `plan`，应无变更和冲突。检查主工程内容、备份位置与用户原始身份。确认自己的副本已关闭且额外输出已移出，再执行以下命令。

```powershell
& $python -B $tool release --project $main
& $python -B $tool status --project $main
```

释放会删除该位置的副本和基线，不会删除主工程、外部备份或系统中的测试存档。位置下次分配会换用新身份。报告验证范围、实际合并状态和仍需处理的冲突。
