# Day 3：可以现场说明和复查的审片闭环

本阶段把已经可运行的编排、改稿和媒体链路收口为一次清晰演示：展示草稿、修改局部、再次查看、批准或拒绝，再用真实日志解释每个决定的影响。计划阶段称Day 3，日志仍使用实际运行日期；不能倒填未来时间。

## 1. 演示前说清媒体和模型边界

当前本地演示使用规则Planner、Pillow分镜卡、按文案生成的节奏测试音和无声AVI，SRT/WAV独立输出。它展示工程编排、状态持久化、依赖更新和错误处理，不是商业模型创作质量。商业API评测没有因这个演示而自动完成。

本次还修复了一个真实问题：重规划用尽后，质量失败的候选曾被照常导出并返回completed。现在保留候选和失败原因，返回quality_rejected，不导出作品。面试时可以解释为什么“运行结束”和“可交付”必须分开。

## 2. 第一个进程：暂停并展示分镜

```powershell
Set-Location 'D:\learning\interview_prep\projects\CutFlow-Agent'
$py = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$work = Join-Path $PWD 'artifacts\day3_review_demo'
& $py scripts\demo_hitl_cli.py --workspace $work --pause-only
```

输出包含真实thread_id、version、Critic反馈和每个镜头的顺序、时长、文案、PNG路径。保存thread_id；此时还没有最终作品输出。打开PNG看分镜卡，核对画幅、文案和时长是否符合目标。

命令没有固定thread_id，每次新运行都会创建新会话。不要从文档复制一个示例ID假装它就是自己的运行。

## 3. 第二个进程：明确批准或拒绝

将以下变量替换为前一步实际输出：

```powershell
$tid = '替换为真实thread_id'
& $py scripts\demo_hitl_cli.py --workspace $work --thread-id $tid `
  --decision approve --expected-version 1
```

`approve`会记录对version 1的批准，然后恢复出片。将`approve`改为`reject`则保存拒绝记录，返回`status=rejected`，不出片。拒绝本身是一项成功完成的审片操作，脚本退出码为0；它不表示创作任务成功。

拒绝后的裸`resume()`会报错。要继续，应修改草稿后再次审片，或明确针对当前版本重新批准并留存新的决定。批准前还会核对当前Critic，人工批准不能绕过自动质量失败。

## 4. 修改一处，并停下来再审

支持对已批准的旧稿或暂停草稿修改：

```powershell
& $py scripts\demo_hitl_cli.py --workspace $work --thread-id $tid `
  --instruction '把第1个镜头文案改为「海风轻轻吹过」' `
  --expected-version 1 --pause-only
```

新稿version递增；脚本重新展示修改后的分镜并停在出片前。原来的批准不会被描述成对新文案的批准。再启动一个进程，按**新输出的版本号**批准：

```powershell
& $py scripts\demo_hitl_cli.py --workspace $work --thread-id $tid `
  --decision approve --expected-version 2
```

旧版本目录仍在，新版本写入独立目录。改单句会更新该镜头的分镜卡、测试音、字幕和最终时间线；未改的镜头素材可复用。不能只改SRT字符串却继续用旧音频，再把这种输出称为一致。

使用过期的expected-version会被拒绝，不会凭用户曾经看过某个旧版本就批准新稿。

## 5. 真正交互式操作

省略`--pause-only`、`--decision`和`--instruction`，终端会提示：

```text
approve 批准 / reject 拒绝 / edit 修改 / pause 稍后处理
```

输入`edit`后再输入修改指令；脚本展示新稿，然后再次要求approve/reject/pause。没有输入或管道EOF会保持未批准，并以退出码2提示需要人工操作，不会把回车或EOF当作授权。

单独提供`--instruction`只会修改并展示新稿，然后要求明确approve/reject/pause；非交互EOF仍保持pending，退出码2。自动化复现必须拆成“修改并`--pause-only`”和“`--decision approve --expected-version N`”两个命令。日志中的脚本批准不等同于真人已经审美评分。

普通`interrupt_before`仍是通用调试断点，不自带人工审批含义；强制审片使用`run(require_review=True)`。demo对新稿启用此参数，并用`begin_review`为旧暂停稿持久化审片约束。已完成的普通稿件通过`refine(require_review=True)`在成功保存新候选时进入审片，失败的修改不会先把旧成稿改为pending。不能靠预览文本代替数据库中的pending。进入审片后，每次refine返回paused/pending，CLI退出码0表示修改已保存，尚未交付；必须批准当前版本才能导出。审片线程拒绝非空`state_patch`，修改只走refine，出片还会核对最新批准记录的版本号，防止旧版本批准复用于新稿。

## 6. 状态与错误如何读

| 对外结果 | 意义 | 是否出片 |
| --- | --- | --- |
| paused | 等待审片或稍后处理 | 尚未出片 |
| rejected | 当前版本被人工拒绝，决定已保存 | 不出片 |
| quality_rejected | 自动Critic/时间线门禁未通过；候选仍可分析 | 不出片 |
| completed | 已通过质量门禁并完成出片 | 返回真实产物路径 |
| failed | 输入、版本、媒体或运行异常 | 查看错误及checkpoint，不声称成功 |

SQLite图运行状态`completed`只表示图终止。质量失败候选同时记录`delivery_status=quality_rejected`，Orchestrator/CLI会将对外结果转换为quality_rejected；不能只看数据库一列推断作品可交付。

所有业务异常均保留可定位的thread_id，关闭数据库连接，并返回非零。若出片时缺失PNG/WAV，应恢复真实文件后从失败checkpoint继续；不能静默生成黑片或静音。已经批准但出片失败的恢复不需要再增加作品版本。

## 7. 正式验收命令与证据

先提交实现代码，使工作区干净，再运行：

```powershell
& $py scripts\run_day3_acceptance.py --out 'D:\learning\interview_prep\day3_evidence\cutflow_new_run'
```

输出目录必须尚不存在。脚本保存实际代码SHA和环境，执行全量pytest，以及分属不同Python进程的暂停、批准v1、改单句后暂停v2、拒绝v2、裸resume阻断、修改v3、拒绝旧版本批准和批准v3。最后核对：

- 旧版本素材和导出文件的SHA-256未变；版本ID稳定，新增版本独立存放。
- 输出JSON等于已保存的最终草稿；SRT包含最终文案，PNG元数据逐镜头与文案一致。
- 修改过的测试音字节确实变化，各WAV为规定PCM格式，真实时长与记录一致。
- AVI逐帧可以解码，帧数与记录一致，时长在帧率量化范围内；主WAV时长与草稿一致。
- 同一16场景×3次×3配置离线消融完整执行，成功与失败都保留。

报告目录含逐步stdout/stderr、状态快照、资产哈希、真实解码结果和final_ablation.json。发生失败时run.json仍会标记failed并写明原因。不要把`--allow-dirty --skip-tests --skip-ablation`开发检查当正式证据。

## 8. 新旧消融该怎样讲

先说明测试的是自建回归集与规则Planner。新版继续记录全部失败trial，也不放宽通过条件；不同点是质量不通过的候选不再进入合成。旧版与新版的延迟、工具调用数可能因此变化，这不等于模型变强，也不能当作同负载性能加速。

具体pass^3、延迟和测试数量引用最新真实运行报告，不在本教程预设。Day 1和Day 2历史报告保留，纠偏追加到对比文档，避免为新实现改写旧实验。

## 9. 现场追问的回答顺序

“我先展示一个可恢复的暂停点，再用版本号绑定审片决定。改稿只使相关素材失效，但最终时间线要重编译。批准同时受质量门禁约束；拒绝会持久化，不能靠裸resume绕过。每一步都有checkpoint、工具记录、原文件哈希和实际媒体解码证据。默认素材是测试后端，所以我把工程正确性与商业模型效果分开说明。”

如果被问分布式多worker或计费exactly-once，明确当前同一thread应串行执行，SQLite的版本比较只防静默覆盖；外部副作用仍需要幂等键、租约与状态核查，审片记录不是完整生产鉴权系统。
