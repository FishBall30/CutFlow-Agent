# Day 2：从可运行草稿到可解释的多轮局部改稿

本文对应冲刺规划的 Day 2 工程目标：从 SQLite checkpoint 加载草稿，执行局部修改、保留未变化的素材、递增版本，并通过本地网关联调验证 HTTP 调用链。这里的 Day 2 表示计划阶段；运行日期、代码 SHA 和数字以对应实验日志为准。

当前采用用户选择的**本地 HTTP fixture 联调**。规则 Planner、Pillow 分镜卡、节奏测试音和无声 AVI 分别验证编排与文件链路；不将其描述成商业 LLM、真实 TTS 或文生图效果。不要背诵“固定节省 70% 成本”：应该现场读取此次修改的素材复用明细。

## 1. 先认识一次修改的数据流

```mermaid
flowchart LR
    A[CLI refine] --> B[加载最新 SQLite checkpoint]
    B --> C[校验版本和完整指令]
    C --> D[复制状态并计算素材变化]
    D --> E[只生成受影响分镜卡和测试音]
    E --> F[重编译全部轨道并校验]
    F --> G[SQLite事务比较旧checkpoint并发布新版本]
    G --> H[render_export重新合成]
    H --> I[保存完成checkpoint及JSON输出]
```

`thread_id` 标识可恢复的工作流会话，`draft_id` 标识同一份作品，`draft.version` 标识作品修订。修改不会重新调用分镜规划器或素材检索；它在已有分镜上计算差异。每一版的出片目录为 `renders/<draft_id>/v<version>/`，新增素材使用唯一前缀，不能覆盖旧版本文件。

## 2. 在本机运行首轮草稿

在 PowerShell 中进入仓库，使用项目自己的 `.venv`。如果环境尚未安装，按照仓库 README 创建环境并安装依赖；不要把缺包误认为模型或业务逻辑错误。

```powershell
Set-Location 'D:\learning\interview_prep\projects\CutFlow-Agent'
$py = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$workspace = Join-Path $PWD 'artifacts\day2_cli'
$raw = & $py -m cutflow_agent.cli run --workspace $workspace --prompt '12秒海边旅行'
if ($LASTEXITCODE -ne 0) { throw '首轮执行失败，请检查 stderr' }
$first = $raw | ConvertFrom-Json
$first | ConvertTo-Json -Depth 8
```

重点看 `thread_id`、`draft_id`、`draft_version`、`critic_feedback.passed`、`timeline_validation.valid` 和 `render_artifacts`。程序走到终点与业务检查通过是两回事，不能只看 `status`。

用文本编辑器打开 `render_artifacts.draft_json_path` 和 SRT；用播放器分别查看 AVI 和 WAV。AVI 没有合并音轨，WAV 是测试音，这一事实不会因为文件可播放而改变。

## 3. 原样执行规划中的组合指令

```powershell
$raw = & $py -m cutflow_agent.cli refine --workspace $workspace `
  --thread-id $first.thread_id `
  --instruction '把第2个镜头改短到2秒，语气更活泼' `
  --expected-version $first.draft_version
if ($LASTEXITCODE -ne 0) { throw '修改失败，请检查 stderr' }
$second = $raw | ConvertFrom-Json
$second.last_refinement | ConvertTo-Json -Depth 8
```

这条命令现在明确解释为：**第 2 镜头改成 2 秒，并把第 2 镜头的语气改活泼**。同一条组合命令中，未另指定对象的语气修改承接最近明确的镜头；不会把全片都改掉。`last_refinement.tone_scopes` 会记录实际作用范围，便于审计。

指令范围约定如下：

| 指令 | 实际范围 |
| --- | --- |
| `把第2个镜头改短到2秒，语气更活泼` | 第2镜头的时长和语气 |
| `第2个镜头语气更活泼` | 只改变第2镜头的语气 |
| `语气更活泼` | 全片语气 |
| `把第2个镜头改短到2秒，全片语气更活泼` | 第2镜头时长，同时改变全片语气 |
| `去掉所有感叹号` | 全片文案及禁用词约束 |
| `改用16:9横屏` | 全片画幅；音频内容未变时可复用音频 |
| `把第1个镜头文案改为「海风，轻轻吹过」` | 单镜头文案；引号内逗号保留 |

这是有边界的指令语法，不是无限制自然语言理解。引号文案修改作为完整单条命令使用，外层引号必须匹配（`「」`、`“”`或英文双引号），文案中的逗号保留。多个带引号的修改命令或额外命令尾巴会拒绝，不能把第二条命令吞进第一句文案。已有“不要感叹号”约束时，活泼风格也不会擅自恢复感叹号。

打开新旧 JSON，对比下列不变量：

- `thread_id`、`draft_id` 不变，版本从上一版递增一。
- 主视频轨第2镜头的 `duration_ms` 为2000；后续镜头起点随前镜头结束时间移动。
- 第1、3、4镜头的内容、素材路径及素材字节保持不变；后续轨道的绝对时间可以变化。
- `regenerated_frames`、`regenerated_audio` 只列真正重建的素材；`reused_frames`、`reused_audio` 表示复用数量。
- 如果原测试音已短于2秒，仅修改时长可能不需要任何上游素材重建；如果超出时长预算，会缩短目标镜头文案并在 `trimmed_narrations` 留痕。

局部素材复用与最终出片是两个层次：局部修改之后，字幕、主音频和AVI仍需整体重新编排、合成。不能把“复用了三组素材”说成“整条链路省了75%时间或费用”。

## 4. 再执行一轮，并验证版本冲突

```powershell
$raw = & $py -m cutflow_agent.cli refine --workspace $workspace `
  --thread-id $first.thread_id --instruction '改用16:9横屏' `
  --expected-version $second.draft_version
if ($LASTEXITCODE -ne 0) { throw '画幅修改失败' }
$third = $raw | ConvertFrom-Json
$third.last_refinement | ConvertTo-Json -Depth 8
```

画幅影响所有分镜卡；旁白未变时，测试音可继续复用。现在仍然使用 `$first.draft_version` 发起修改应被拒绝。CLI 返回非零退出码，stdout为空，stderr给出JSON错误；其中 `checkpoint_status`、`draft_version` 是保存状态，`status=failed` 是本次命令结果，两者可以分别为 `completed` 和 `failed`。

`expected_version` 在生成媒体之前检查，避免明显过期请求浪费工具调用。为了处理检查之后仍发生的竞争，`SQLiteCheckpointer.save_revision` 在 `BEGIN IMMEDIATE` 写事务中再次比较旧checkpoint的step和创建时间，再插入新版本。这避免静默覆盖，仍不等于分布式 exactly-once。并发编辑可能在最终比较前生成未被引用的本地素材；本项目要求同一thread的执行和恢复串行化。

## 5. 换进程、换当前目录，仍能继续

每次 CLI 调用本来就是新的解释器进程。工作目录入口会先解析为绝对路径，工具产物路径也随之使用绝对路径；因此新进程可以在不同当前目录下，用同一个绝对 `--workspace` 和 `--thread-id` 找到原稿与素材。

这一修复针对新创建的工作区。旧checkpoint如果早已保存了相对媒体路径，应先从创建它的原当前目录使用，或重新生成演示；程序不会猜测一个不明确的旧相对路径应该指向哪里。

人工审片仍可使用：

```powershell
& $py scripts\demo_hitl_cli.py --workspace $workspace --pause-only
# 保存输出的新 thread_id，另开进程时将 <thread_id> 替换为真实值：
& $py scripts\demo_hitl_cli.py --workspace $workspace --thread-id '<thread_id>' `
  --instruction '把第1个镜头文案改为「海风轻轻吹过」'
```

该入口先在 `render_export` 前暂停，改稿后再恢复出片。字幕修改会走 `refine` 的依赖更新，不能只修改字幕字符串却继续复用不一致的测试音。

## 6. 失败时到底保存了什么

| 失败位置 | checkpoint/版本 | 后续处理 |
| --- | --- | --- |
| 未知指令、越界镜头、过期版本 | 原checkpoint保持不变 | 修正指令或重新加载版本 |
| 生成修改镜头的素材失败 | 尚未发布新版本；原稿保持不变 | 排除原因后重试同一修改，可能存在未引用的本地临时素材 |
| 新版本已发布，但出片失败 | 新version已保存，状态为failed，next_node为render_export | 修复原因后`resume(thread_id)`，沿用该version及已生成素材 |
| HITL暂停期间文件缺失、损坏或WAV格式错误 | 恢复时明确失败 | 修复真实文件后再resume，不用黑画面/静音冒充成功 |

Python恢复入口示例：

```python
from cutflow_agent.workflow import CutFlowOrchestrator

agent = CutFlowOrchestrator(r"D:\learning\interview_prep\projects\CutFlow-Agent\artifacts\day2_cli")
try:
    result = agent.resume("替换为真实thread_id")
    print(result.status, result.state["draft"]["version"])
finally:
    agent.long_term_memory.close()
    agent.checkpointer.close()
```

CLI的run/refine分支也用`try/finally`释放两个SQLite连接。run在执行前生成thread_id，所以进入工作流后失败时，stderr中的ID仍可用来查询失败checkpoint和恢复。业务错误输出JSON并返回1；参数解析错误仍由argparse显示用法及返回非零。

## 7. 本地网关联调怎样解释

在相邻 `AIGC-Gateway-Runtime` 仓库执行其 `scripts/run_day2_e2e_bridge.py`，由脚本启动本地fixture、网关和CutFlow工作流三个进程，并保存请求审计与指标。CutFlow的`OpenAICompatibleLLMClient`将分镜请求发送到网关的`/v1/chat/completions`，严格验证响应JSON和分镜字段；失败时默认不会回退规则Planner。

检查 `planner_calls` 中的 `source=http` 只能证明执行了HTTP路径。要同时结合上游进程与审计记录，表述为“真实跨进程HTTP联调，模型输出来自本地fixture”；不能仅凭字段名称说“已跑真实商业模型”。本轮不需要在命令行或日志放入商业API密钥。

## 8. 验证与证据如何对应

```powershell
& $py -m pytest tests\test_refinement.py tests\test_refinement_cli.py tests\test_media_integrity.py -v
# 正式交付前由统一验收运行全量测试、独立CLI场景和网关联调：
& $py -m pytest -v
```

有判别力的回归分别检查：原文组合指令只修改第2镜头；全片语气仍可显式选择；未变化素材的SHA-256不变；不同当前目录与不同进程恢复；过期版本在工具调用前拒绝；生成失败不发布版本；导出失败恢复仍是同一版本；CLI失败路径释放数据库。

最终实验应绑定实现提交SHA，并保存命令、环境、退出码、逐步版本和实际复用数据，再用独立日志提交保存。测试通过数量与运行耗时会随提交变化，本文不固定填写未执行的新数字；以最新报告中的原始输出为准。

## 9. 面试追问练习

**为什么不重新规划整片？** 因为用户已经认可大部分草稿。已有镜头具有稳定ID、媒体路径和约束，只需根据变化字段传播失效。局部修改更可预测，也便于解释哪些素材被复用；未知指令直接拒绝，而不是猜测。

**时长改短了，为什么后续镜头时间也变了？** 片段内容未改，绝对时间仍必须波纹移动。主轨连续性是时间线的不变量，因此重编译全部轨道；素材依赖则可以局部更新，这两个范围不能混淆。

**怎样证明你没有偷偷重生成全部素材？** 比较修改前后未涉及镜头的路径和SHA-256，再检查工具调用审计与`last_refinement`。如果只看某张图外观相同，仍不能证明后台没有重复执行。

**如果两个浏览器同时改稿？** 客户端带expected_version，服务端先快速拒绝过期版本，再以SQLite事务做checkpoint比较交换。当前实现防止静默覆盖，但没有分布式租约和fencing；生产中还要处理并发执行、超时后的未知副作用和未引用素材清理。

**断点恢复能保证不重复收费吗？** 不能。checkpoint记录已提交的状态，外部调用成功但保存之前崩溃仍有重复风险。应给外部副作用设计幂等键和状态查询，而不是只凭SQLite就承诺exactly-once。

**你实际发现并修过什么？** 原组合指令将局部语气误当全片，导致全部素材重建；原相对路径在换cwd后无法恢复。前者用显式作用范围和局部复用断言修复，后者在入口固定绝对工作区并用独立CLI进程验证。随后区分生成失败与出片失败各自的版本边界，防止恢复时错误地多增一版。
