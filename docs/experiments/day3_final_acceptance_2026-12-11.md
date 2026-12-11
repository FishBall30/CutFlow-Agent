# Day 3 正式验收：质量门禁、持久审片与最终消融

实际运行时间为 **2026-12-11 16:10:42.848437—16:12:54.046466，Asia/Shanghai**，总计131.198秒。Day 3是工作包名称，没有倒填未来日期。此次使用本地规则Planner和测试媒体后端，`external_llm_tested=false`。

## 版本、环境与证据入口

- 实现提交：`e8eae5d10d0652b5a9e9aa02c31fbb455c104bbb`。启动时工作区干净；结束时HEAD未变。
- `src/`、`tests/`、`scripts/`中的Python源码及`requirements-repro.txt`、`pyproject.toml`共30个文件记录SHA-256，前后清单一致。`code_sha_unchanged=true`、`source_hashes_unchanged=true`。
- Windows 11 / CPython 3.12.10 / 仓库独立`.venv`。Pillow12.3.0、NumPy2.5.2、OpenCV5.0.0.93、pytest8.4.2、packaging26.4，完整记录见[environment.txt](../../reports/runs/20261211-final-acceptance/environment.txt)。
- `development_mode=false`，`pytest_skipped=false`，`ablation_skipped=false`，没有使用开发跳过选项。
- 原始日志先写入仓库外目录，再完整归档到`reports/runs/20261211-final-acceptance/`；归档与暂存目录逐文件SHA-256相同。历史Day 1/Day 2报告保留。

正式运行命令：

```powershell
.\.venv\Scripts\python.exe scripts\run_day3_acceptance.py `
  --out 'D:\learning\interview_prep\final_evidence_staging\formal\CutFlow-20261211-final'
```

复跑时需使用新的输出目录。完整入口：[运行记录](../../reports/runs/20261211-final-acceptance/run.json)、[pytest日志](../../reports/runs/20261211-final-acceptance/pytest.stdout.txt)、[媒体解码](../../reports/runs/20261211-final-acceptance/media_decode.json)、[全部消融明细](../../reports/runs/20261211-final-acceptance/final_ablation.json)、[操作教程](../day3_walkthrough.md)。源码与测试先提交，实验日志另行归档；本报告不预填尚未创建的报告提交SHA。

## 全量测试与八步审片

全量 **76项测试通过，63.79秒**；pytest摘要没有warning，stderr为空，退出码0。验收脚本记录9个case：1次pytest和8步审片。测试覆盖首次pending、旧暂停稿接管、拒绝恢复、过期批准、状态补丁绕过防护、修改后重新审批、旧成稿修改失败不变以及普通断点恢复兼容性。

| 步骤 | 实际行为 | 预期与实测退出码 |
| --- | --- | --- |
| 01 初次暂停 | version1，持久pending，无导出 | 0 / 0 |
| 02 新进程批准v1 | 明确approve，保存当前版本决定并实际出片 | 0 / 0 |
| 03 修改并暂停 | 第1镜头改为“海风轻轻吹过”，version2；只重建该镜头图/音，其他镜头保持一致；尚未导出v2 | 0 / 0 |
| 04 拒绝v2 | 保存reject决定，不出片 | 0 / 0 |
| 05 尝试裸resume | 恢复被ValueError阻断；包装进程断言预期拒绝成立 | 0 / 0 |
| 06 修改被拒稿 | 第1镜头改为“海风掠过窗边”，version3，重新pending | 0 / 0 |
| 07 用旧version2批准 | 实际当前稿为v3，CLI明确失败，检查点不变 | 1 / 1 |
| 08 新进程批准v3 | 明确approve，质量与时间线检查通过，实际合成最终版本 | 0 / 0 |

审片thread为`review_acb4512f18`，draft_id始终为`draft_68729aa15a`，决定顺序为approve(v1)→reject(v2)→approve(v3)。这些是验收脚本发出的明确决定，证明审批协议和持久化行为，不等同于真人审美评分。预期失败完整保留：[裸resume阻断](../../reports/runs/20261211-final-acceptance/05_bare_resume_blocked.stdout.txt)、[过期批准stderr](../../reports/runs/20261211-final-acceptance/07_stale_approval_rejected.stderr.txt)。

普通`interrupt_before`仍用于调试断点；强制审片由`require_review=True`或`begin_review`持久启用。审片线程不接受非空`state_patch`；改稿保存为pending后正常返回paused，必须批准当前版本。`export_recomposed`只在实际合成成功后为true，暂停修改不能冒充已经出片。旧普通成稿通过`refine(require_review=True)`进入审片，非法指令或媒体生成失败不会提前改变原检查点。

## 媒体和旧版本检查

最终产物实际逐帧解码得到 **96帧、8fps、12秒**；主WAV为12000ms，4张PNG验证通过，字幕与最终文案一致。修改音频的哈希确实变化；累计跟踪的20个历史素材/导出文件哈希保持不变。最终状态和清单见[v3状态](../../reports/runs/20261211-final-acceptance/08_approve_v3.state.json)、[v3及历史产物哈希](../../reports/runs/20261211-final-acceptance/08_approve_v3.artifacts.json)。交付时另打开最终PNG复核，“海风掠过窗边”中文显示清晰；这项视觉核对不能替代用户对画面质量的评价。

本机产物目录为`artifacts/20261211T161042848437+0800-day3-acceptance/renders/draft_68729aa15a/v3/`。PNG为Pillow分镜卡，WAV为正弦波节奏测试音，AVI没有嵌入音轨，音频与SRT单独输出。媒体文件被Git忽略，公开仓库保存可重建代码、状态快照、日志及哈希清单，不能把这些素材称为真实TTS或文生图模型输出。

## 最终离线消融

同一自建16场景，每场景3个trial，每配置48条轨迹，三配置共 **144条**。`pass^3`是三次都通过的场景占比，不是至少一次通过；规则Planner与固定种子不支持将该值外推为真实模型线上可靠性。

| 配置 | 业务通过trial | pass@1 | pass^3 | 平均延迟ms | P95延迟ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| A1 单次规划 | 3/48 | 6.25% | 1/16 = 6.25% | 293.82 | 363.69 |
| A2 重规划闭环 | 39/48 | 81.25% | 13/16 = 81.25% | 436.95 | 569.51 |
| A3 闭环与长期记忆 | 48/48 | 100% | 16/16 = 100% | 420.03 | 510.77 |

三组时间线Schema有效率均100%；工具成功率均100%指重试后的逻辑调用成功率，不代表无瞬态故障。A2/A3各有45条轨迹触发重规划，对应恢复率分别80%和100%。原字段`trial_completion_rate`表示业务判据通过比例，不能按字面解读为仅程序跑完。

失败数据没有筛掉：A1只有S08通过，45条失败轨迹均保留`critic_failed`和`missing_render_artifact`；其中另有9条画幅偏好不匹配、12条禁用词泄漏，原因可以重叠。A2仍有S04/S05/S07的9条历史画幅偏好失败；A3在此固定回归集没有失败。质量拒绝保留候选、Critic反馈和状态轨迹供分析，不再合成失败候选，也不记录成功作品回忆；缺导出原因不会被当作工具成功或业务通过。

上述pass^3与历史报告一致。新版本对质量失败候选跳过合成，延迟和工具调用的测量范围因此改变；表中延迟只描述本次离线、无AVI消融运行，不能直接与旧版耗时比较并声称优化，也不能推断商业API费用节省。完整逐例失败原因保存在[final_ablation.json](../../reports/runs/20261211-final-acceptance/final_ablation.json)。

## 交付边界

本次证明的是可恢复的本地工作流、局部依赖更新、明确审片门禁及可检查的真实文件。外部商业模型未调用；未验证真实生成媒体质量、独立隐藏测试集、生产鉴权或分布式exactly-once。同一thread仍要求串行编辑和恢复；失败生成可能遗留未引用媒体文件。面试时应结合[Day 2报告](day2_acceptance_2026-12-11.md)和[Day 3操作教程](../day3_walkthrough.md)解释这些边界。
