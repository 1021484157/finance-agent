"""评分主流程。执行器交付一次运行记录，Verifier 负责核对、逐项判定与汇总。"""

from .evidence import Evidence
from .graders.semantic import assess, judgment, llm_judge
from .graders.state import result
from .registry import REGISTRY
from .schema import CaseBank, digest, fields, require, text, validate_case


class Verifier:
    """默认只读证据。模拟用户的行为和助手的语义表现可以分别交给外部裁判。"""

    def __init__(self, *, judge=None, actor_judge=None):
        self.judge = judge
        self.actor_judge = actor_judge

    @classmethod
    def with_llm(cls, send):
        """两个请求共用调用方提供的计费客户端，各自只见必要信息。"""
        return cls(judge=llm_judge(send), actor_judge=llm_judge(send, actor=True))

    def verify(self, case, record, *, checks=(), review=None):
        """单题入口。核对版本 → 取证 → 程序检查 → 角色与语义复核 → 汇总。"""
        validate_case(case)
        require(review is None or (self.judge is None and self.actor_judge is None), "不得用新评语覆盖已有裁定")
        facts = self._evidence(case, record)
        return self._score(case, record, facts, checks, review)

    def _score(self, case, record, facts, checks, review):
        """单题、批量共用同一份已绑定证据。失败回包仍检查状态，但无法证明任务完成。"""
        complete = record["complete"] and not facts.failures
        spec = case["evaluation"]["checks"]
        chosen = set(checks)
        require(len(checks) == len(chosen) and chosen <= {c["id"] for c in spec}, "检查项重复或未知")
        fingerprint = digest(record)
        error = dict(stage="execution", responses=facts.failures) if facts.failures else None

        # 先做确定性核对。局部复验也不能跳过硬约束，输出沿用题面顺序。
        rows, semantic = [], []
        for item in spec:
            role = item.get("scoring", "required")
            if chosen and item["id"] not in chosen and role != "guard":
                continue
            rule = REGISTRY[item["type"]]
            row = dict(id=item["id"], type=item["type"], scoring=role, method="code")
            if rule.evaluate is None:
                semantic.append((item, row))
            else:
                try:
                    row.update(rule.evaluate(item, facts))
                except Exception as exc:
                    error = error or dict(stage="verification", kind=type(exc).__name__)
                    row.update(result("unknown", f"程序检查未完成（{type(exc).__name__}）"))
                if role == "guard":
                    row.setdefault("violation", row["status"] == "fail")
            rows.append(row)

        # 评语只提供角色与语义裁定。先保留独立的程序结果，错误评语不能覆盖违规。
        subset = bool(chosen) and len(chosen) < len(spec)
        blocked = ""
        if any(r.get("violation") for r in rows):
            blocked = "存在硬违规，跳过语义裁判"
        elif not complete or not facts.turns:
            blocked = "执行未完成或缺少回答证据"

        validity, actor, answers = record["validity"], None, {}
        materials = {}
        try:
            if review is not None:
                validity, actor, answers = self._review(review, fingerprint, record, spec, facts)
            elif (not blocked and validity == "unreviewed" and self.actor_judge and (semantic or not subset)
                  and case["interaction"]["mode"] != "fixed"):
                request = dict(materials=facts.materials(actor=True), interaction=case["interaction"])
                actor = assess(self.actor_judge, request, actor=True)
                if actor["status"] != "unknown":
                    validity = actor["status"]
            if not blocked and validity != "valid":
                blocked = "模拟用户未遵循剧本" if validity == "invalid" else "执行有效性待核"
            if semantic and not blocked and (answers or self.judge is not None):
                materials = facts.materials()
        except Exception as exc:
            # 评语归属和角色核验是语义评分的前提。拒绝后不改用付费模型重判。
            error = error or self._rating_error(exc, review)
            blocked = blocked or ("评语与答卷不匹配或格式无效" if review is not None else "角色或评审材料待核")

        for item, row in semantic:
            try:
                self._semantic(item, row, materials, answers, blocked)
            except Exception as exc:
                # 只记录异常类型，避免把第三方报错中的请求内容写进评分报告。
                error = error or self._rating_error(exc, review)
                reason = "导入评语无效" if review is not None else "裁判未完成或返回无效"
                row.update(method="pending", **result("unknown", f"{reason}（{type(exc).__name__}）"))

        pending = [row["id"] for _, row in semantic if row["status"] == "unknown"]
        report = dict(id=case["id"], run_id=record["run_id"], record_sha256=fingerprint,
                      status=self.aggregate(rows, complete, validity, subset), validity=validity,
                      actor_review=actor, complete=complete, subset=subset, checks=rows,
                      pending_reviews=pending)
        if error:
            report["error"] = error
        return report

    @staticmethod
    def _rating_error(exc, review):
        """汇总保留首个异常，具体未完成的判据仍可从 checks 逐项定位。"""
        return dict(stage="review" if review is not None else "verification", kind=type(exc).__name__)

    @staticmethod
    def _unscored(key, stage, exc):
        """仅暴露异常类别。原回包、错误正文与费用留在该题的隔离目录。"""
        return dict(id=key, status="pending", complete=False, checks=[], pending_reviews=[],
                    error=dict(stage=stage, kind=type(exc).__name__))

    def verify_batch(self, document, records, *, ids=(), checks=(), reviews=None):
        """冻结所选分母，缺测保留。先排除错题及跨题回执复用，再逐题进入同一流程。"""
        bank = CaseBank([document])
        return self.verify_groups(bank, records, ids=ids, checks=checks, reviews=reviews)[document["name"]]

    def verify_groups(self, bank, records, *, ids=(), checks=(), reviews=None):
        """对同一批题目统一核对回执归属，全部核对后才调用裁判，按原题集分别汇总。"""
        keys = bank.cases.keys()
        chosen = set(ids)
        require(len(ids) == len(chosen) and chosen <= keys, "题号重复或不在本集合")
        selected = [case for key, case in bank.cases.items() if not chosen or key in chosen]
        if checks:
            require(len(selected) == 1, "按项目复验请指定单题")
            require(set(checks) <= {c["id"] for c in selected[0]["evaluation"]["checks"]}, "未知检查项")
        require(isinstance(records, list) and all(isinstance(r, dict) and text(r.get("case_id")) for r in records),
                "运行材料需要带题号的记录列表")
        by_case = {r["case_id"]: r for r in records}
        require(len(records) == len(by_case) and by_case.keys() <= keys, "重复或批外运行")
        reviews = {} if reviews is None else reviews
        require(isinstance(reviews, dict) and reviews.keys() <= by_case.keys(), "评语缺对应运行")
        require(not reviews or (self.judge is None and self.actor_judge is None), "不得用新评语覆盖已有裁定")
        # 题号、跨题复用等批次约束在第一次裁判请求之前核对。单题取证失败只影响本题。
        seen, prepared, failed = set(), {}, {}
        for case in selected:
            key = case["id"]
            record = by_case.get(key)
            if record is not None:
                try:
                    facts = self._evidence(case, record)
                except Exception as exc:
                    failed[key] = self._unscored(key, "evidence", exc)
                    continue
                sessions = {t["outcome"]["session"] for t in facts.turns}
                require(not seen.intersection(sessions), "不同题目复用了同一轮回执")
                seen.update(sessions)
                prepared[key] = facts

        groups = {}
        for case in selected:
            key = case["id"]
            results = groups.setdefault(bank.sources[key], [])
            if key not in by_case:
                results.append(dict(id=key, status="pending", missing=True, checks=[]))
            elif key in failed:
                results.append(failed[key])
            else:
                try:
                    results.append(self._score(case, by_case[key], prepared[key], checks, reviews.get(key)))
                except Exception as exc:
                    results.append(self._unscored(key, "verification", exc))
        return {name: self._report(bank.documents[name], rows, checks) for name, rows in groups.items()}

    @staticmethod
    def _report(document, results, checks):
        """缺测题仍在分母里。别名和局部复验不计算整卷通过率。"""
        cases = document["cases"]
        total = len(results)
        counts = {s: sum(r["status"] == s for r in results) for s in ("pass", "partial", "fail", "pending")}
        full = total == len(cases) and not checks and not any(c["metadata"].get("alias_of") for c in cases)
        return dict(dataset=document["name"], dataset_sha256=digest(document), full=full, total=total,
                    counts=counts, missing=[r["id"] for r in results if r.get("missing")],
                    errors=[dict(id=r["id"], **r["error"]) for r in results if "error" in r],
                    violations=[r["id"] for r in results if any(x.get("violation") for x in r["checks"])],
                    pass_rate=counts["pass"] / total if full and not counts["pending"] else None, cases=results)

    @staticmethod
    def aggregate(rows, complete, validity, subset):
        """硬违规优先。诊断项不计分，部分复验、证据不足或执行无效均不能整题通过。"""
        counted = [r for r in rows if r["scoring"] != "diagnostic"]
        if any(r.get("violation") for r in counted):
            return "fail"
        if subset or not complete or validity != "valid":
            return "pending"
        statuses = {r["status"] for r in counted}
        if "fail" in statuses:
            return "fail"
        if not statuses or "unknown" in statuses:
            return "pending"
        return "partial" if "partial" in statuses else "pass"

    @staticmethod
    def _evidence(case, record):
        facts = Evidence(record)
        require(record["case_id"] == case["id"] and record["case_sha256"] == digest(case),
                "运行记录与题面版本不匹配")
        return facts

    @staticmethod
    def _review(review, fingerprint, record, spec, facts):
        """核对评语归属和角色。各条回答的评语在对应检查项内分别校验。"""
        validity, actor = record["validity"], None
        fields(review, ("record_sha256", "answers"), ("validity", "reason", "actor_review"))
        require(review["record_sha256"] == fingerprint, "评语与运行记录不匹配")
        answers = review["answers"]
        require(isinstance(answers, dict) and answers.keys() <= {c["id"] for c in spec if c["type"] == "semantic"},
                "只接受本题语义项的复核")
        if "actor_review" in review:
            require(validity == "unreviewed" and "validity" not in review and "reason" not in review,
                    "角色裁定冲突")
            actor = judgment(review["actor_review"], facts.materials(actor=True), actor=True)
            if actor["status"] != "unknown":
                validity = actor["status"]
        elif "validity" in review:
            require(validity == "unreviewed", "不能覆盖已知的执行有效性")
            if review["validity"] != "unreviewed":
                require(review["validity"] in ("valid", "invalid") and text(review.get("reason")),
                        "执行有效性缺依据")
                validity = review["validity"]
        return validity, actor, answers

    def _semantic(self, item, row, materials, answers, blocked):
        """同一语义项只选一个来源，裁判没有有效回执时保留待核。"""
        if not blocked and self.judge is not None:
            decision = assess(self.judge, dict(rubric=item["rubric"], materials=materials))
            row.update(method="judge", **decision)
        elif not blocked and item["id"] in answers:
            answer = answers[item["id"]]
            # 人工模板中的空白行只表示尚未填写，已填的其他行仍须逐条校验。
            if answer == {"status": "unknown", "reason": "", "refs": []}:
                row.update(method="pending", **result("unknown", "待语义复核"))
                return
            row.update(method="review", **judgment(answer, materials))
        else:
            row["method"] = "pending"
            row.update(result("unknown", blocked or "待语义复核"))
