# Agent 评测

一条任务可以用固定对话、单次追问或连续模拟用户执行。执行器记录每步的请求、响应和状态。Verifier 按题目声明逐项检查交付结果、状态和必要的过程约束，工具次数单独统计。

## 评分流程

入口是 [Verifier.verify](verifier/pipeline.py)。它绑定题面和回执，提取实际交付与状态，按 [注册表](verifier/registry.py) 逐项检查，最后调用 `aggregate` 汇总。批量入口 `verify_batch` 先核对题号和会话归属，再逐题调用同一个方法。

批量报告在 `errors` 中单列执行、取证和评分异常。服务失败时仍检查已发生的写入，硬违规照常判失败，证据不足的题保留在分母中并标为待核，其他题继续评分。题号重复、跨题复用同一回执等整批归属冲突会在调用裁判前拒绝。

- [状态与过程](verifier/graders/state.py) 核对结果、轨迹和资源用量。[账户写入](verifier/graders/account.py) 按每次确认核对草稿、范围及实际变动。
- [语义裁判](verifier/graders/semantic.py) 可由调用者显式接入。模拟用户先核对剧本执行，角色有效后才按各项判据评助手。两个请求分别提供材料，未知或无效的执行保留待核，硬违规仍计入。
- `Verifier.with_llm(send)` 接收自备的 `send(messages)`，返回模型生成的 JSON 字符串。每次调用会把对应材料交给该客户端。请先对材料脱敏并设置费用上限。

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
| `outcome_match` | 最终响应或指定轮的字段。缺字段与空列表分别处理 |
| `state_match` | 末步状态。可用 `where` 选行，用 `count` 核数量，用 `expected` 核同一条记录的字段 |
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
