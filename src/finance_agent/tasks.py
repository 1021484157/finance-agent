"""通用会话待办。只维护当前会话的编号、任务文本和进度，业务交付由对应工具确认。"""

import re

LIVE_TASK_STATES = {"pending", "waiting_input", "waiting_confirmation", "ready", "running", "paused", "failed"}


def task_numbers(question):
    """只认界面显示的编号，六位证券代码和普通金额不作编号。"""
    return {int(s) for s in re.findall(r"[#＃](\d{1,5})(?!\d)", question)}


def numbers_of(task):
    """同一主任务和它的前置项共享编号空间。"""
    return {item["number"] for item in [task, *task.get("prerequisites", [])] if "number" in item}


def referenced_tasks(tasks, question):
    numbers = task_numbers(question)
    return [t for t in tasks if t["session"] in question or numbers_of(t) & numbers]


def fill_numbers(tasks, *, changed):
    """只给新项分配编号。已取消的编号不复用，已有项不重排。"""
    children = (c for c in changed.get("prerequisites", []) if "number" not in c)
    new = sorted(children, key=lambda c: c["status"] != "completed")
    if "number" not in changed:
        new.append(changed)
    if new:
        last = max((n for t in tasks for n in numbers_of(t)), default=0)
        for number, item in enumerate(new, last + 1):
            item["number"] = number


def put_task(tasks, changed):
    """按内部 ID 替换快照中的一项，其他项和显示顺序不动。"""
    result = list(tasks)
    for i, task in enumerate(tasks):
        if task["session"] == changed["session"]:
            result[i] = changed
            return result
    # 确认卡也可直接新建任务。只在首次加入列表时分配编号。
    if "number" not in changed:
        changed = dict(changed)
        fill_numbers(tasks, changed=changed)
    return [*result, changed]


def resolve_target(tasks, request, question):
    """模型选择 ID，程序核对归属及显式编号。撤销只接受本句的直接引文。"""
    if request.operation == "create":
        if request.task_id:
            raise ValueError("新建不传 task_id，已有待办用 update。")
        return None
    task = next((t for t in tasks if t["session"] == request.task_id), None)
    if not task or task["status"] not in LIVE_TASK_STATES:
        raise ValueError("任务已结束或不属于当前会话，请核对 task_id。")
    numbers = task_numbers(question)
    # 只核对模型所选目标与显式编号的对应关系，不推断被提及任务的操作。
    if task.get("kind") == "general" and request.operation in {"complete", "update"}:
        if numbers and task["number"] not in numbers:
            raise ValueError("显式编号不属于当前主任务，请核对待办列表。")
        return task
    if request.operation == "cancel":
        quote = (request.cancel_quote or "").strip()
        if task["status"] == "running" or len(quote) < 2 or quote not in question:
            raise ValueError("请核对任务状态并逐字引用本轮要求立即撤销的原话。")
        # 同句可能同时要求保留另一项。明确给出目标编号时，按撤销分句单独核对。
        numbers = task_numbers(quote) or numbers
        if numbers and numbers != {task["number"]}:
            raise ValueError("撤销原话必须指向要取消的主任务编号。")
    if numbers - numbers_of(task):
        raise ValueError("显式编号不属于当前主任务，请核对待办列表。")
    return task


def change_general(tasks, task, request, session):
    """只更新普通任务。交付型任务不能靠勾选进度获得完成状态。"""
    if task is not None and task.get("kind") != "general":
        raise ValueError("该任务只能由对应业务工具交付。")
    if request.operation == "complete":
        return {**task, "status": "completed", "last_session": session}
    if task is None:
        task = {"kind": "general", "status": "pending", "origin_session": session}
        fill_numbers(tasks, changed=task)
        task["session"] = f"{session}:{task['number']}"
    elif request.title is None:
        raise ValueError("修改普通待办需要完整的任务文本。")
    title = (request.title or "").strip()
    if not title or len(title.splitlines()) != 1:
        raise ValueError("请填写单行待办标题。")
    return {**task, "title": title, "last_session": session}


def cancel_task(task, session):
    """只取消指定主任务和仍在等待的子项，不级联其他任务。"""
    changed = {**task, "status": "cancelled", "last_session": session}
    if task.get("prerequisites"):
        changed["prerequisites"] = [{**c, "status": "cancelled"} if c["status"] == "waiting_input" else c
                                    for c in task["prerequisites"]]
    return changed


def general_line(task):
    """普通待办的先后关系保留在单行说明里，列表不额外推算状态。"""
    mark = "x" if task["status"] == "completed" else " "
    return f"[{mark}] #{task['number']} {task['title']} task_id={task['session']}"
