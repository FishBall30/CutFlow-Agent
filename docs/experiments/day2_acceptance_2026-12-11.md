# Day2正式验收：局部改稿、CLI与失败边界

实际运行：2026-12-11 13:01:21—13:02:40，Asia/Shanghai。Day2是工作包名称；没有倒填12月12日日志。用户选择本地联调，本报告不包含外部模型评测。

## 版本与复现

- 实现Commit A：`29dcaf1a0aa7baac330aac9f78d9b7e949f0ecfb`，启动时工作区干净。
- Windows 11 / CPython 3.12.10 / 仓库独立`.venv`；依赖见[environment.txt](../../reports/runs/20261211T130121057061+0800-day2-acceptance/environment.txt)。
- 原命令：`.\.venv\Scripts\python.exe scripts/run_day2_acceptance.py --out D:\learning\interview_prep\day2_evidence_staging\formal\CutFlow-20261211-day2`。
- 两仓库均在仓库外暂存正式日志，完成后原样复制进`reports/runs/`，逐文件SHA-256比较无差异；源码测试先提交，报告另行提交。
- 原始证据：[run.json](../../reports/runs/20261211T130121057061+0800-day2-acceptance/run.json)、[完整pytest输出](../../reports/runs/20261211T130121057061+0800-day2-acceptance/pytest_stdout.txt)、[改稿后状态](../../reports/runs/20261211T130121057061+0800-day2-acceptance/02_local_combined.state.json)、[产物哈希](../../reports/runs/20261211T130121057061+0800-day2-acceptance/06_landscape.artifacts.json)。

## 实际结果

全量 **63项测试通过，75.71秒**，未跳过测试。随后执行6次独立CLI进程：首次生成从相对workspace开始，后续进程切换cwd并使用绝对workspace继续。

| 场景 | 观察与判据 | 结果 |
| --- | --- | --- |
| 初次生成 | completed，version=1，有实际媒体文件 | 通过 |
| `把第2个镜头改短到2秒，语气更活泼` | version=2；第2镜头2000ms；只重建shot_02的1张图/1段测试音，复用3张图/3段音；其余镜头字段不变 | 通过 |
| 使用过期version=1编辑 | CLI退出1；保存状态仍completed/version2；checkpoint与文件清单均未变 | 预期拒绝通过 |
| 未支持的删除素材指令 | CLI退出1；checkpoint及文件清单未变 | 预期拒绝通过 |
| 去掉所有感叹号 | version=3；所有文案均无中英文感叹号 | 通过 |
| 改用16:9横屏 | version=4；1280×720画布；重建4张图、0段音，复用4段音；Critic与时间线检查通过 | 通过 |

同一draft_id保持不变，逐版校验32个素材/导出文件的SHA-256，未覆盖旧版本。最终产物11秒、88帧；最初12秒中的第二镜头从3秒缩短到2秒，因此总时长减少1秒，其余镜头的绝对时间随时间线移动。

可在本机打开`artifacts/20261211T130121057061+0800-day2-acceptance/workspace/renders/draft_f2617482b2/v4/`。PNG是分镜卡、WAV是测试音、AVI不含嵌入音轨；媒体被Git忽略，公开源码可重建。

## 新发现及回归

1. 原组合指令将局部语气扩大到全片。现在承接最近指定的镜头，并以`tone_scopes`审计；单独语气命令与显式“全片”保留全局含义。
2. 原相对媒体路径随cwd变化失效。现在工作区入口解析绝对路径；旧的相对路径checkpoint不自动猜测迁移。
3. 贪婪caption正则可能吞下两条带引号命令。现在要求单组匹配外层引号，保留句内逗号，拒绝混合尾巴与不匹配引号。
4. CLI公开refine并输出结构化错误；run失败返回实际thread_id，便于定位失败checkpoint。
5. 新回归区分生成失败与导出失败：前者不发布新版本，后者保留已发布版本供resume；过期版本在工具调用前拒绝。最终CAS仍可能晚于媒体生成，因此不保证没有孤立文件。

操作与面试追问见[逐步教程](../day2_walkthrough.md)。开发期[六进程预演](../../reports/runs/20261211T125506449150+0800-day2-development/run.json)保留`clean_before_run=false`及`pytest_skipped=true`，它不代替本次正式证据。

## 跨服务与边界

Gateway以相同CutFlow SHA完成健康、HTTP503、非法JSON、非法分镜Schema四种三进程测试，详见[Gateway正式报告](https://github.com/FishBall30/AIGC-Gateway-Runtime/blob/main/docs/experiments/day2_acceptance_2026-12-11.md)。模型端为本地fixture，未实测商业模型输出质量、费用或生成媒体能力。

本次局部编辑减少的是该次素材调用数量；最终字幕、主音频和视频仍重新合成，不能据此声称固定70%费用或端到端时延节省。同一thread仍要求串行执行/恢复，未实现分布式exactly-once。
