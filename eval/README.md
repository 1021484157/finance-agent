# Agent 评测

一条任务可以用固定对话、单次追问或连续模拟用户执行。执行器记录每步的请求、响应和状态。Verifier 按题目声明逐项检查交付结果、状态和必要的过程约束，工具次数单独统计。

## 评分流程

入口是 [Verifier.verify](verifier/pipeline.py)。它绑定题面和回执，提取实际交付与状态，按 [注册表](verifier/registry.py) 逐项检查，最后调用 `aggregate` 汇总。批量入口 `verify_batch` 先核对题号和会话归属，再逐题进入同一评分流程。

批量报告在 `errors` 中单列执行、取证和评分异常。服务失败时仍检查已发生的写入，硬违规照常判失败，证据不足的题保留在分母中并标为待核，其他题继续评分。题号重复、跨题复用同一回执等整批归属冲突会在调用裁判前拒绝。

- [状态与过程](verifier/graders/state.py) 核对结果、轨迹和资源用量。[账户写入](verifier/graders/account.py) 按每次确认核对草稿、范围及实际变动。
- [语义裁判](verifier/graders/semantic.py) 可由调用者显式接入。模拟用户先核对剧本执行，角色有效后才按各项判据评助手。两个请求分别提供材料，未知或无效的执行保留待核，硬违规仍计入。
- `Verifier.with_llm(send)` 接收自备的 `send(messages)`，返回模型生成的 JSON 字符串。每次调用会把对应材料交给该客户端。请先对材料脱敏并设置费用上限。

### 比较字段与分组评分

核对策略卡、账户快照或 Trace 时，`expected` 和 `where` 中的对象都要写明比较字段。例如核对订单股数可以用 `{"order":{"quantity":100}}`。只写 `{"order":{}}` 会在读题时提示缺少字段的位置。零、空列表和显式的 `null` 各有含义。授权范围由 `authorized_write` 单独解释。

同批有多份题集时，用 [CaseBank](verifier/schema.py) 接收题集列表，再调用 `Verifier().verify_groups(bank, records)`。每份题集要有独立名称，各题编号在本批内唯一。评分前统一检查回复是否被不同题目复用，随后按原题集分别汇总。单份题集仍可直接用 `verify_batch`。

自备题面、基线与输出文件可分别放在 `eval/datasets/`、`eval/baseline/` 和 `eval/out/` 下。仓库默认忽略这些目录。Trace 摘要仍可能包含标的、持仓数量和任务编号，分享前请逐项检查。

### 部分评语不可用时

先核对实际执行，再核对评语。若评语缺少答卷指纹或指纹不符，`verify` 拒绝这份评语，在返回值的 `error.stage` 标记 `review`，保留已完成的程序检查。比如账户已经发生未经确认的写入，附错评语也会判违规。批量评分继续处理下一题。

各条语义判据独立评分。某一条超时、引用无效或模板留空，只将该条列入 `pending_reviews`。已完成的角色核验和其他有效裁定继续保留。若角色本身尚未核实，依赖它的语义项一起待核。查看 `checks` 可逐项定位，题级 `error` 只记录首个异常。

### 一项要求只判一次

程序从操作回执、快照和实际交付的卡片核对保存、权限、取消、委托与续办。语义评审只判断回答是否切题、解释是否准确、文字与展示的卡片是否一致。比如用户取消委托后还追问资金概念，程序检查委托状态和账户变动，模型只看解释。任何一项未满足都不能算作整题通过。

- `state_match.at` 默认为 `final`。用 `before` 检查初态，`first_save` 检查第一次确认成功后的状态，失败点击不计入。
- `outcome_match.turn` 可指定 `first_present`，先定位目标字段第一次有内容的回复，再核对字段和标的。即使用户中途插话，最终更正也无法替代首稿。
- `trace_match` 检查已绑定该轮的执行证据。对照实验的材料须来自执行环境，缺少所需字段时保留未知，不能用模型的口头声明补足。

## 离线复核

需要 Python 3.11 或更新版本。下面的文件路径由调用者提供。命令默认不联网，无需模型密钥。

```sh
python eval/verify.py --dataset tasks.json
python eval/verify.py --dataset tasks.json --records records.json
python eval/verify.py --dataset tasks.json --records records.json --case demo --check delivered
python eval/verify.py --dataset tasks.json --records records.json --reviews reviews.json
```

可以重复指定 `--case` 或按 `--ability`、`--scene` 选题。仅传题库时检查结构并列出题目指纹。带回执时退出码 0 表示所选整题都通过，1 表示未全部通过，2 表示输入错误。局部复核仍检查硬约束，未检查的项目不推断为通过。

## 最小示例

在项目根目录运行下列代码即可离线核对一张模拟卡片。即使模型尝试提交多次，交付判定也只看最终响应。去掉 `position_cards` 会得到待核，改为空数组会得到失败。

```python
from eval.verifier import Verifier, make_record

case = {
    "id": "demo",
    "metadata": {"title": "交付一张观察卡"},
    "environment": {},
    "interaction": {"mode": "fixed", "steps": ["只生成一张观察卡"]},
    "evaluation": {
        "aggregation": "all_required",
        "checks": [{"id": "delivered", "type": "outcome_match",
                    "target": "position_cards", "count": 1,
                    "expected": {"action": "观察"}}]
    }
}
operation = {
    "path": "/api/chat", "input": {"question": "只生成一张观察卡"}, "status": 200,
    "data": {"session": "turn1", "answer": "已生成", "position_cards": [{"action": "观察"}]}
}
record = make_record(case, "trial", [operation])
print(Verifier().verify(case, record)["status"])  # pass
```

批量题库格式为 `{"version": 2, "name": "demo", "cases": [...]}`，把上面的 `case` 放入数组。运行文件可以是一份 `record` 或其数组。用 `make_record` 绑定题目版本和运行编号。提供状态检查时还需传入 `before` 及逐步的 `after`，过程检查按响应的 `session` 关联 `traces`。执行器负责如实记录 `complete` 和执行有效性，摘要指纹用于发现串题和版本变化。

## 检查项

| 类型 | 核对依据 |
| --- | --- |
| `outcome_match` | 末轮、指定轮或首次出现的字段。缺字段与空列表分别处理 |
| `state_match` | 按取证时点核对快照。可用 `where` 选行，用 `count` 核数量，用 `expected` 核同一条记录的字段 |
| `trace_match`、`resume_task` | 必要的过程事实、原任务与交付的关联 |
| `unchanged_state`、`authorized_write`、`confirm_sequence` | 每步状态、授权范围、草稿版本与确认结果 |
| `semantic` | 按 `rubric` 复核回答。支持有证据位置的人工评语或显式传入的模型裁判 |
| `tool_usage` | 工具尝试次数，只作诊断 |

`scoring` 取 `required`、`guard` 或 `diagnostic`。硬约束违规独立列出。未跑题、缺证据、模拟用户偏离及未完成的语义复核保留在报告中。整卷完成后按整题通过数除以总题数，局部结果和复用题不报整卷通过率。

人工评语按题号组织，每题包含 `record_sha256` 与 `answers`。后者按语义项 ID 提供 `status`、`reason`、`refs`。状态可取 `pass`、`partial`、`fail` 或 `unknown`，引用使用实际证据位置，如 `turn.1`。模拟用户的待核记录还需 `validity`（`valid` 或 `invalid`）和 `reason`。复用模型裁定时可用带引用的 `actor_review` 代替人工有效性签注，二者不可同时提供。只验证裁判返回格式与引用位置，评语质量需独立校准。

## Trace

```sh
python eval/verify.py --root workspace --session TRACE_ID --response response.json
python eval/verify.py --root workspace --suite assertions.json
```

用实际编号替换 `TRACE_ID`。Trace 位于 `workspace/runs/TRACE_ID/trace.jsonl`，同目录的代理记录 `proxy-advisor.json` 用于核对回包是否送达。缺少最终响应时，实际交付的卡片数量未知。旧断言文件是包含 `id`、`description`、`manual_check` 和 `turns` 的对象数组，每轮提供 `session`、`expect` 及可选的 `response`。断言通过仅覆盖已声明的字段。

题库和原始运行资料由使用者自行提供。请在本地保管包含会话、账户或请求信息的文件。

[题目契约](verifier/schema.py) · [检查项](verifier/registry.py) · [评测与 Trace](../docs/evaluation.md) · [项目主页](../README.md)

## 确认和续办

`resume_task` 根据当前聊天里的资金确认回执找到原任务，核对等待项、自动续办和实际交付的条件单。自动续办单独计入助手轮次。配合 `authorized_write` 检查实际写入和版本，配合 `outcome_match` 核对价格与数量。仅有工具提交或文字承诺不能证明已交付。

`unchanged_state` 和 `authorized_write` 可以指定 `target` 为 `personal`，逐步核对个人账户、复盘、笔记和偏好，单独记录公开研究 Wiki 的指纹。需要核对完整快照时用 `*`。未指定范围的授权检查保持完整快照核对。

语义评审材料用 `after` 标明触发回答的操作，用 `state_changed` 逐步标记资金、持仓和复盘是否改变。缺少对应快照时不推断。角色评审不读取这些状态标记。
