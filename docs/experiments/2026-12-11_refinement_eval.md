# 2026-12-11 增量改稿与人工审片实测

- 代码：`ea0a1553b47ce025ba271c13d1df2a0a2bad943a`，开始前工作区干净。
- 开始时间：2026-12-11 12:32:01 +08:00；没有借用 Day 2/3 日期。
- 命令：`.venv\Scripts\python.exe scripts\run_refinement_eval.py`；Python 3.12.10 / Windows，包版本见 `environment_packages.json`。本次新独立环境 packaging 为 26.4；最初 `requirements-repro.txt` 记录旧环境26.3，两者区别保留。
- 证据：[原始目录](../../reports/runs/20261211T123201721084+0800-refinement/)、`run.json`、`pytest_stdout.txt`、`ablation_report.json`、`hitl_stdout.txt`、`artifact_verification.json`。

## 实测结果

完整 **30 项测试通过，58.61 秒**。16 场景 × 3 trials × 3 配置，共144条离线轨迹：A1 `pass^3=6.25%`，A2 `81.25%`，A3 `100%`，与Day1业务判据一致；P95分别504.82、775.55、612.68 ms。硬件负载与环境不同，不据此宣称性能优化。

四镜头草稿将第2镜头从3秒改到2秒：总时长12秒变11秒，draft_id保持、version从1增至2，后续轨道波纹移动。原测试音已短于2秒，**复用4帧+4音频、再生成素材0次**，重合成88帧AVI；单次编辑耗时87.816 ms。原帧SHA-256全部保持。这里100%减少的是该案例的上游素材调用，不是端到端成本，最终视频仍需合成。

新Python解释器恢复暂停草稿并修改第1句为“海风轻轻吹过”：只再生成1帧+1测试音，复用另3帧+3测试音，version增至2。单独解码验证：4个PNG可读，AVI可解码96帧、8fps，WAV为12秒/16kHz；AVI没有音轨。该案例素材调用从全量8次降到2次，即75%，不能外推为所有任务固定降幅。

## 证据边界与随后发现

本次为确定性规则Planner与本地测试媒体；`external_llm_tested=false`。没有外部模型、真实语音或图像生成质量结论。

随后只读审查发现HITL暂停后若媒体文件丢失，旧渲染器会静默用黑画面/静音继续；PNG中文也被原ASCII降级丢弃。这些是此SHA的已知缺陷，后续修复与补充测试需对应新的代码SHA，不能用本报告代替新版本验证。
