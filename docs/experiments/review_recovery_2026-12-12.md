# 12月12日补充实验：批准持久化、出片失败与跨进程恢复

本次补充[昨日八步审片验收](day3_final_acceptance_2026-12-11.md)未直接覆盖的组合路径：批准当前版本已保存，但出片读取到损坏素材；恢复相同素材字节后，新进程只重跑失败节点，不增加版本或重复审批。核心工作流未改动，仅新增可复现实验脚本。

## 真实时间、提交与环境

- 北京时间 **2026-12-12 09:55:21.504289—09:57:42.439996**。
- 实现提交A：`047963b36b7c9ebb017aa28ac718586dc8c51b8d`；开始工作区干净，结束HEAD不变，31个源码/测试/脚本/配置文件SHA-256前后一致。日志与报告由后续证据提交B保存。
- Windows / Python3.12.10 / 独立虚拟环境；[完整依赖](../../reports/runs/20261212-review-recovery/environment.stdout.txt)。外部LLM未调用，媒体仍是Pillow卡片、测试音及无声AVI。
- **76项全量测试通过，137.29秒，无warning，stderr为空**。[pytest原文](../../reports/runs/20261212-review-recovery/pytest.stdout.txt)。本次与Gateway验证并行执行，测试时长不能直接与昨日比较并归因为性能变化；未做专门性能对照。
- [run.json](../../reports/runs/20261212-review-recovery/run.json)包含全部命令、实际PID/cwd、退出码、时间、前后源码摘要与边界。共10次子进程捕获：pip依赖快照、pytest及8步业务操作。31份原始文件归档后逐文件SHA-256一致。

复现（当前仓库，使用新的输出目录）：

```powershell
.\.venv\Scripts\python.exe scripts\run_review_recovery.py --out '<新的证据目录>'
```

默认执行全量测试，正式验收拒绝脏工作区。`--allow-dirty --skip-tests`仅是标明开发性质的预演；本次正式运行均未启用。今天没有单独重跑144条完整消融，它们仍由12月11日正式报告提供；pytest内部的小规模评测测试不能冒充新的完整消融。

## 八步真实进程实验

全部业务命令在新建的另一个工作目录启动，继续同一个SQLite工作区；每一步是独立OS进程，顺序执行。

| 步骤 | 动作与持久结果 | 实际退出码 |
| --- | --- | ---: |
| 01 | 建立v1，审片pending，暂停在render_export前 | 0 |
| 02 | 明确批准v1并导出，记录12个v1图/音/导出文件哈希 | 0 |
| 03 | 第1镜头文案改为“海风轻轻吹过”，生成独立v2素材，等待批准 | 0 |
| 04 | 故障注入后明确批准v2；批准已保存，导出因损坏PNG失败 | 1，预期失败 |
| 05 | 恢复原字节后，新进程直接resume；v2成功导出 | 0 |
| 06 | 修改为“海风掠过窗边”，生成v3并再次pending | 0 |
| 07 | 明确拒绝v3 | 0，保存拒绝决定 |
| 08 | 新进程尝试裸resume被ValueError阻断，检查点完全不变 | 1，预期失败 |

故障注入的准确时序是：**先损坏pending v2的PNG，再运行批准CLI；批准持久化后，渲染因已损坏的图片失败**。没有声称本实验在批准之后才修改文件，也没有模拟强杀进程或机器断电。

## 为什么能恢复而不重复审批

1. `review`检查当前草稿版本、质量和时间线，保存`review_status=approved`以及`approve(v2)`决定，然后调用`resume`。
2. `compose_timeline_video`读取PNG失败。CLI原始错误为`RuntimeError`，含工具名、损坏文件名和`cannot identify image file`；Pillow独立验证也返回`UnidentifiedImageError`。[错误原文](../../reports/runs/20261212-review-recovery/04_approve_v2_export_fails.stderr.txt)。
3. 状态图保存`status=failed`、`next_node=render_export`；草稿仍为v2、批准仍有效、没有有效`render_artifacts`，`export_recomposed=false`。这说明“审批决定”和“执行结果”必须分开表达。
4. 实验恢复相同的15728字节PNG。损坏前和恢复后的SHA-256均为`08265166d49b59a8606e30df6ebe2f526daf481947b33683c375409644fa2dde`，与损坏文件不同。[完整注入记录](../../reports/runs/20261212-review-recovery/fault_injection.json)。
5. 新进程读取失败checkpoint，继续`render_export`。草稿内容与版本不变；审批历史仍为approve(v1)、approve(v2)，数量 **2→2**；trace仅追加一次成功render_export，`export_recomposed`才变为true。
6. 恢复产物实际解码为 **96帧、8fps、12秒**；WAV为12000ms。12个v1文件哈希在失败、恢复及拒绝v3之后均保持一致。[媒体验证](../../reports/runs/20261212-review-recovery/recovered_media.json)、[旧稿清单](../../reports/runs/20261212-review-recovery/v1_artifact_hashes.json)。

实验最后的最新草稿是**被拒绝的v3**，而可播放的恢复产物是v2；不能把拒绝的v3当成已导出。v3裸resume被拦截后无v3导出目录，checkpoint与拒绝前的快照一致。[拦截原文](../../reports/runs/20261212-review-recovery/08_rejected_resume_blocked.stderr.txt)。

## 边界与追问

**批准后能否替换同一路径的素材？** 当前审批绑定`draft.version`，没有绑定所有文件内容摘要。此实验主动恢复原字节并核验哈希，因此支持同一输入的恢复；它不能证明系统自动阻止同路径换内容后复用批准。生产演进需要不可变/内容寻址素材以及审批绑定manifest摘要，并检查相关信任边界。

**永久错误是否只尝试一次？** 本次错误日志明确显示MCP尝试3次后才报错。当前客户端没有把损坏媒体这类永久错误单独分类为立即失败，不能讲成已经实现完整的可重试/不可重试分类。

**是否等于exactly-once或崩溃一致性证明？** 不是。同一thread顺序执行，测试的是可捕获执行异常后的跨进程恢复；未覆盖强杀、断电、并发恢复的fencing或外部副作用去重。本实验只确认没有重复追加审批决定、没有覆盖旧版本，不能外推成所有副作用恰好一次。
