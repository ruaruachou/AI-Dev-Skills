# AI 开发 Skills

把可复用的开发工作流带到另一台电脑。当前收录 [Unity 多会话隔离开发](unity-session-isolation/SKILL.md)。

在主工程按下 Play 后，可以让多个 Codex 会话分别改代码、调参数、跑测试。每个会话只操作自己的副本。开发会话审核通过后，独立后台进程会等你结束试玩，再核对差异、备份、合并并触发 Unity 导入和编译。无需再给 Codex 发消息。

[下载 ZIP](https://github.com/ruaruachou/AI-Dev-Skills/archive/refs/heads/main.zip) · [使用说明](unity-session-isolation/SKILL.md) · [管理脚本](unity-session-isolation/scripts/unity_sessions.py)

## 换电脑怎么装

直接把下面这段发给新电脑上的 Codex 即可。

> 请从 https://github.com/ruaruachou/AI-Dev-Skills 安装 unity-session-isolation 到本机 Codex 的 skills 目录。保留已有规则，把本页的「全局约定」追加到全局 AGENTS.md，避免重复。运行仓库里的离线测试，先不要打开 Unity 或改游戏工程。

也可以下载 ZIP，解压后把完整的 `unity-session-isolation` 文件夹放进 `~/.codex/skills/`。自定义了 `CODEX_HOME` 时放进其下的 `skills/`。最终应直接看到 `skills/unity-session-isolation/SKILL.md`。新开一个 Codex 会话，输入以下内容即可试用。

> 使用 $unity-session-isolation，只读查看这个 Unity 主工程的状态和副本占用情况，暂时不要创建副本。

只安装 Skill 可以按需调用。如果希望之后开发都自动遵守，再把下面这段加入本机 `~/.codex/AGENTS.md` 或目标项目的 `AGENTS.md`。已有规则请保留。

### 全局约定

```markdown
## Unity 并行开发与试玩保护

- 涉及 Unity 工程改动、编译、测试、调参或构建时，先使用 $unity-session-isolation。只读分析和纯文档工作不用副本。
- 用户独占主工程和 Game 窗口。每个开发会话按需独占一个真实副本，同一会话复用，每个主工程最多三个。满额等待。所有编辑、运行和验证只指向自己的副本，隔离存档、调参和测试服务。
- 核对计划、关闭副本并移出额外输出后，使用 queue --plan <摘要> 排队，查询 status 确认后台进程。等用户自行退出 Play，确认空闲后自动合并、导入并核验编译。整个编辑器已关闭时合并，下次打开时导入。遇到冲突或错误保留工作。用户无需再通知。
```

## 它怎样保护试玩

| 时机 | 行为 |
| --- | --- |
| 开始工作 | 仅在有需要时复制 Assets、Packages、ProjectSettings。每份拥有单独的工程路径、缓存和本机存储身份。 |
| 已有三个会话 | 第四个会话无法占用其他人的位置。位置释放后再申请，换用新目录和新存档身份。 |
| 用户仍在 Play | 暂停也视为试玩。正在编译、重载、场景未保存或状态不明时同样不写回。 |
| 可以合并 | 比对初始快照、主工程和副本。对同一 C# 文件可以提前审查不重叠的具体组合。未审核的冲突会停止整批合并。有删除操作时需要显式确认。 |
| 合并完成 | 核验写入，空闲时自动导入并检查编译结果。成功后回收位置，保留前后备份。 |

## 依赖与边界

- 脚本使用 Python 3.10+ 标准库。已在 Windows 上验证。PowerShell 示例与故障处理见 [SKILL.md](unity-session-isolation/SKILL.md)。
- 要在 Unity 编辑器保持打开时判断能否合并，需要支持 `unity status`、`editor status`、`script eval`、`script recompile_status` 和 `console status` 的 Unity CLI 与项目连接。缺少 CLI 时，脚本只在能确认所有 Unity 编辑器都已关闭且无残留锁时放行。无法确认状态时保留副本。
- 后台进程独立于聊天和前台命令，等待不限 30 分钟。任务保存在本机，队列空了进程自动退出。关机、注销或进程意外退出后，可以用 `resume --project <主工程路径>` 恢复待处理任务。没有系统开机自启项。已启动的其他工具或未遵守约定的会话仍可能直接修改主工程。
- Windows 的常规存档与 PlayerPrefs 使用独立公司名和产品名。项目自建的共享目录、EditorPrefs 键、云端数据和外部服务需要额外隔离。该流程不会隔离机器的 CPU、显存和磁盘负载。
- 实体副本和初始快照占用磁盘，首次打开副本要重新导入。不要把本地副本与备份提交到版本库。若主工程在仓库内，建议把相应的 `<工程名>_ForAI[0-2]/` 和 `.<工程名>.ai-sessions/` 加入本地排除清单。
- 状态检查与文件替换之间存在短暂时间差。合并期间避免再次进入 Play。脚本按文件备份和替换，发生中断时请检查日志并保留现场。

## 运行离线测试

在仓库根目录执行以下命令。测试会在临时目录构造项目和模拟编辑器状态，无需启动 Unity。

```sh
python -B -m unittest discover -s unity-session-isolation/scripts -v
```
