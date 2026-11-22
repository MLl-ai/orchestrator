#!/usr/bin/env python3
"""orchestrator 的确定性状态机：建 run、校验计划、算下一步、记账、看进度。

    python plan.py init --project <dir> --goal "..." [--max-rounds 30] [--max-retry 2]
    python plan.py validate <plan.json>
    python plan.py next <plan.json> [--all]
    python plan.py record <plan.json> --task T1 --event dispatch|pass|fail|block|skip \
        [--review <review.json>] [--checks <checks.json>] [--note "..."]

    python plan.py status <plan.json>

这里只做判断得了的事：结构校验、依赖拓扑、状态转移、重试计数、无进展检测。
拆解好不好、产物够不够、验收过不过，都不在这里。

退出码：0 正常 / 2 用法或文件错误 / 3 有阻塞需人工 / 4 状态泄漏 /
        5 预算耗尽 / 6 计划未过审 / 7 待集成评审
"""

import argparse
import datetime
import json
import os
import random
import re
import sys

SCHEMA_VERSION = 2
TASK_STATUS = {"pending", "running", "judging", "passed", "failed", "blocked", "skipped"}
DONE_STATUS = {"passed", "skipped"}
EXIT_OK, EXIT_USAGE, EXIT_BLOCKED, EXIT_LEAK, EXIT_BUDGET, EXIT_UNREVIEWED, EXIT_INTEGRATION, EXIT_PROBE = 0, 2, 3, 4, 5, 6, 7, 8
ID_RE = re.compile(r"^T\d+[a-z]?$")

# 计划评审只在任务数达到这个量级时才强制——两条以内的活，评审计划比做还贵
PLAN_REVIEW_THRESHOLD = 3


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def die(msg, code=EXIT_USAGE):
    print("错误：" + msg)
    sys.exit(code)


def load(path):
    if not os.path.isfile(path):
        die("找不到计划文件：%s" % path)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        die("计划文件不是合法 JSON：%s（第 %d 行第 %d 列）" % (path, e.lineno, e.colno))


def save(path, plan):
    plan["updated_at"] = now()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def norm(p):
    return str(p).replace("\\", "/").strip().lstrip("./")


def covered_by(target, scopes):
    t = norm(target)
    for s in scopes:
        s = norm(s).rstrip("/")
        if t == s or t.startswith(s + "/"):
            return True
    return False


# ---------- 校验 ----------

def item_errors(item, where):
    if not isinstance(item, dict):
        return ["%s 必须是对象" % where]
    e = []
    if not isinstance(item.get("no"), int):
        e.append("%s 缺整数 no" % where)
    kind = item.get("type")
    if kind not in ("check", "judge"):
        e.append("%s type 必须是 check 或 judge" % where)
    elif kind == "check" and not str(item.get("cmd", "")).strip():
        e.append("%s 是 check 但没有 cmd" % where)
    elif kind == "judge" and not str(item.get("text", "")).strip():
        e.append("%s 是 judge 但没有 text" % where)
    if not isinstance(item.get("blocker", True), bool):
        e.append("%s blocker 必须是布尔值" % where)
    return e


def find_cycle(tasks):
    by_id = {t["id"]: t for t in tasks}
    state = {}

    def walk(tid, stack):
        if state.get(tid) == 1:
            return stack[stack.index(tid):] + [tid]
        if state.get(tid) == 2:
            return None
        state[tid] = 1
        for dep in by_id[tid].get("depends_on", []):
            if dep not in by_id:
                continue
            found = walk(dep, stack + [tid])
            if found:
                return found
        state[tid] = 2
        return None

    for t in tasks:
        found = walk(t["id"], [])
        if found:
            return found
    return None


def validate_plan(plan):
    errs = []
    if plan.get("version") != SCHEMA_VERSION:
        errs.append("version 必须是 %d" % SCHEMA_VERSION)
    for key in ("run_id", "goal", "project"):
        if not str(plan.get(key, "")).strip():
            errs.append("%s 不能为空" % key)
    if plan.get("status") not in {"running", "blocked", "done", "aborted"}:
        errs.append("status 非法：%r" % plan.get("status"))

    budget = plan.get("budget") or {}
    for key, dflt in (("max_rounds", 30), ("max_retry_per_task", 2), ("max_parallel", 3)):
        if not isinstance(budget.get(key), int) or budget[key] < 1:
            errs.append("budget.%s 必须是正整数" % key)
    # max_retry=1 意味着任何一次 fail 立刻 blocked，没有重派机会。
    # 默认 2 是合理值；显式设 1 必须在 plan_review.nits 里写明理由，否则拒绝派单。
    retry = budget.get("max_retry_per_task")
    if retry == 1:
        nits = " ".join(str(x) for x in (plan.get("plan_review") or {}).get("nits") or [])
        if "max_retry" not in nits and "重试" not in nits and "预算" not in nits:
            errs.append("budget.max_retry_per_task=1 没有重派机会（默认 2）。"
                        "要么改回 2，要么在 plan_review.nits 里写明为何刻意用 1")
    if not isinstance(budget.get("rounds_used"), int):
        errs.append("budget.rounds_used 必须存在且为整数")

    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return errs + ["tasks 必须是非空数组"]

    ids = [t.get("id") for t in tasks]
    seen = set()
    for tid in ids:
        if not isinstance(tid, str) or not ID_RE.match(tid):
            errs.append("任务 id 非法：%r（应形如 T1 / T12 / T2a）" % tid)
        elif tid in seen:
            errs.append("任务 id 重复：%s" % tid)
        seen.add(tid)

    for t in tasks:
        tid = t.get("id", "?")
        where = "任务 %s" % tid
        for key in ("title", "goal"):
            if not str(t.get(key, "")).strip():
                errs.append("%s 缺 %s" % (where, key))
        if t.get("status") not in TASK_STATUS:
            errs.append("%s status 非法：%r" % (where, t.get("status")))
        if not isinstance(t.get("attempts", 0), int):
            errs.append("%s attempts 必须是整数" % where)

        deps = t.get("depends_on", [])
        if not isinstance(deps, list):
            errs.append("%s depends_on 必须是数组" % where)
            deps = []
        for d in deps:
            if d == tid:
                errs.append("%s 依赖了自己" % where)
            elif d not in seen:
                errs.append("%s 依赖了不存在的 %s" % (where, d))

        outputs = t.get("outputs", [])
        if not isinstance(outputs, list) or not outputs:
            errs.append("%s outputs 不能为空" % where)
            outputs = []
        scope = t.get("scope", [])
        if not isinstance(scope, list) or not scope:
            errs.append("%s scope 不能为空：改现有文件的任务必须声明可动范围" % where)
            scope = []
        for o in outputs:
            if scope and not covered_by(o, scope):
                errs.append("%s 的产物 %s 不在 scope 内" % (where, o))

        items = t.get("acceptance", [])
        if not isinstance(items, list) or not items:
            errs.append("%s acceptance 不能为空" % where)
            continue
        for it in items:
            errs.extend(item_errors(it, "%s 的验收项" % where))
        nos = [i.get("no") for i in items if isinstance(i, dict)]
        if len(set(nos)) != len(nos):
            errs.append("%s 的验收项 no 有重复" % where)
        if not [i for i in items if isinstance(i, dict) and i.get("blocker", True)]:
            errs.append("%s 所有验收项都标了 blocker=false，这条任务永远不会判失败" % where)

    cyc = find_cycle([t for t in tasks if isinstance(t.get("id"), str) and t.get("id") in seen])
    if cyc:
        errs.append("依赖成环：%s" % " → ".join(cyc))

    integ = plan.get("integration_acceptance")
    if not isinstance(integ, list) or not integ:
        errs.append("integration_acceptance 不能为空：整体完成也要能被验收")
    else:
        for it in integ:
            errs.extend(item_errors(it, "集成验收项"))

    # status 只能由 record 写；与任务状态推算不一致，说明被手改过或写到一半失败
    if plan.get("status") != "aborted" and tasks and not errs:
        probe = {"tasks": tasks, "integration_review": plan.get("integration_review")}
        recompute_status(probe)
        if probe["status"] != plan.get("status"):
            errs.append("plan.status 漂移：文件记 %r，按任务状态应为 %r（只应由 record 写）"
                        % (plan.get("status"), probe["status"]))

    return errs


# ---------- 推进 ----------

def by_id(plan):
    return {t["id"]: t for t in plan["tasks"]}


def ready_tasks(plan):
    retry = plan["budget"]["max_retry_per_task"]
    index = by_id(plan)
    out = []
    for t in plan["tasks"]:
        if t["status"] not in ("pending", "failed"):
            continue
        if t.get("attempts", 0) >= retry:
            continue
        if all(index[d]["status"] in DONE_STATUS for d in t.get("depends_on", []) if d in index):
            out.append(t)
    return out


def recompute_status(plan):
    tasks = plan["tasks"]
    if plan.get("aborted_by_user"):
        plan["status"] = "aborted"
        return
    if any(t["status"] == "blocked" for t in tasks) and not any(
        t["status"] in ("running", "judging") for t in tasks
    ):
        plan["status"] = "blocked"
        return
    if all(t["status"] in DONE_STATUS for t in tasks):
        integ = plan.get("integration_review") or {}
        plan["status"] = "done" if integ.get("verdict") == "pass" else "running"
        return
    plan["status"] = "running"


def add_log(plan, task_id, event, detail=""):
    plan.setdefault("log", []).append(
        {"ts": now(), "task": task_id, "event": event, "detail": detail}
    )


def apply_checks(task, checks):
    if not checks:
        return []
    want = {i["no"]: i for i in task["acceptance"] if i["type"] == "check"}
    bad = []
    for c in checks:
        no = c.get("no")
        if no not in want:
            bad.append("验收项 %r 不是 check 类型，不能塞 checks" % no)
            continue
        want[no]["pass"] = bool(c.get("pass"))
        want[no]["exit"] = c.get("exit")
        want[no]["output_tail"] = str(c.get("output_tail", ""))[:800]
    return bad


def do_record(plan, path, task_id, event, review, checks, note):
    index = by_id(plan)
    if task_id not in index:
        die("没有任务 %s" % task_id)
    task = index[task_id]

    if event == "dispatch":
        if task["status"] not in ("pending", "failed"):
            die("%s 当前是 %s，不能派单（只允许 pending / failed）" % (task_id, task["status"]))
        budget = plan["budget"]
        if budget["rounds_used"] >= budget["max_rounds"]:
            die("轮次预算已用尽（%d/%d），先升预算或收工" % (budget["rounds_used"], budget["max_rounds"]))
        task["status"] = "running"
        task["attempts"] = task.get("attempts", 0) + 1
        budget["rounds_used"] += 1
        add_log(plan, task_id, "dispatch", "attempt %d" % task["attempts"])

    elif event in ("pass", "fail"):
        if task["status"] not in ("running", "judging"):
            die("%s 当前是 %s，不能记 %s" % (task_id, task["status"], event))
        if review is None:
            die("记 %s 必须带 --review <评审 JSON>" % event)

        # check 项必须显式取证：漏传 --checks 时 check 项的 pass 留在缺省 False，
        # 会把本来该 pass 的任务静默记成 fail。宁可拒绝记账，也不写错状态。
        need_checks = [i for i in task["acceptance"] if i["type"] == "check"]
        if need_checks and not checks:
            die("%s 有 %d 条 check 验收项，记 %s 必须传 --checks <取证 JSON>，"
                "否则 check 项按未通过处理、会把任务记错。缺证据就按协议判 fail 并如实写 failures。"
                % (task_id, len(need_checks), event))
        bad_checks = apply_checks(task, checks)
        if bad_checks:
            die("%s 的 --checks 与验收项对不上：%s" % (task_id, "；".join(bad_checks)))

        # 评审编号是判读的唯一锚点：写错 no 时 i_pass 查不到 criteria，
        # 原本只会打印警告却把任务静默判 fail。编号不匹配一律拒绝记账。
        judge_items = [i for i in task["acceptance"] if i["type"] == "judge"]
        want_nos = [i["no"] for i in judge_items]
        crit = review.get("criteria") or []
        got_nos = [c.get("no") for c in crit if isinstance(c, dict)]
        if len(crit) != len(judge_items) or sorted(got_nos, key=str) != sorted(want_nos, key=str):
            die("%s 评审编号与 judge 验收项不匹配：任务期望 %s，评审给了 %s。"
                "派评审体时必须在 prompt 里逐条列出 judge 项的 no，且 criteria.no 只能填这些编号。"
                % (task_id, want_nos, got_nos))
        if str(review.get("task") or "") not in ("", task_id):
            die("%s 评审 JSON 的 task 字段是 %r，与本次记账任务不符"
                % (task_id, review.get("task")))

        prev_failures = set((task.get("review") or {}).get("failures") or [])

        verdict = "pass" if event == "pass" else "fail"
        if review.get("verdict") not in (None, verdict):
            print("警告：评审自报 %r 与记录事件 %r 不一致，以事件为准" % (review.get("verdict"), verdict))
        review["verdict"] = verdict

        judge_items = [i for i in task["acceptance"] if i["type"] == "judge"]
        crit = review.get("criteria") or []
        if len(crit) != len(judge_items):
            print("警告：评审给了 %d 条判定，但本任务有 %d 条 judge 验收项" % (len(crit), len(judge_items)))
        for c in crit:
            if c.get("pass") and not str(c.get("evidence", "")).strip():
                print("警告：第 %r 条判了通过却没给证据，按失败处理" % c.get("no"))
                c["pass"] = False

        task["review"] = review
        failed_blocker = [i["no"] for i in task["acceptance"] if i.get("blocker", True) and not i_pass(task, i)]
        review["blocker_failed"] = failed_blocker

        if verdict == "pass" and not failed_blocker:
            task["status"] = "passed"
            add_log(plan, task_id, "pass", "attempt %d" % task["attempts"])
        elif verdict == "pass" and failed_blocker:
            task["status"] = "failed"
            add_log(plan, task_id, "fail", "自报通过但阻塞项 %s 未过" % failed_blocker)
        else:
            now_failures = set(review.get("failures") or [])
            retry = plan["budget"]["max_retry_per_task"]
            if prev_failures and now_failures and prev_failures == now_failures:
                task["status"] = "blocked"
                add_log(plan, task_id, "stall", "失败原因与上次完全相同，停止重试")
            elif task["attempts"] >= retry:
                task["status"] = "blocked"
                add_log(plan, task_id, "fail", "重试 %d 次仍不过，转 blocked" % task["attempts"])
            else:
                task["status"] = "failed"
                add_log(plan, task_id, "fail", "attempt %d" % task["attempts"])
        if note:
            task["notes"] = note

    elif event == "block":
        task["status"] = "blocked"
        if note:
            task["notes"] = note
        add_log(plan, task_id, "block", note)

    elif event == "skip":
        if task["status"] == "passed":
            die("%s 已通过，不能 skip" % task_id)
        # blocked → skip 是合法路径：人工裁定「这条做不了/转人工」后转 skipped。
        # 协议 §5 与 SKILL.md §11 已同步写明；必须带 note 记录是谁的裁定、为什么。
        if task["status"] == "blocked" and not note:
            die("把已阻塞的 %s 转 skip 必须带 --note，写清人工裁定与去向（转人工/取消），"
                "否则 blocked 的事实会无声消失" % task_id)
        task["status"] = "skipped"
        if note:
            task["notes"] = note
        add_log(plan, task_id, "skip", note or "人工裁定跳过")

    else:
        die("未知事件 %r" % event)

    recompute_status(plan)
    save(path, plan)


def i_pass(task, item):
    if item["type"] == "check":
        return bool(item.get("pass"))
    for c in (task.get("review") or {}).get("criteria") or []:
        if c.get("no") == item["no"]:
            return bool(c.get("pass"))
    return False


# ---------- 命令 ----------

def cmd_init(args):
    project = os.path.abspath(args.project)
    if not os.path.isdir(project):
        die("项目目录不存在：%s" % project)
    run_id = "%s-%04x" % (datetime.datetime.now().strftime("%Y%m%d-%H%M"), random.randint(0, 0xFFFF))
    run_dir = os.path.join(project, ".orchestrator", "runs", run_id)
    for sub in ("artifacts", "dispatch", "review"):
        os.makedirs(os.path.join(run_dir, sub), exist_ok=True)
    plan = {
        "version": SCHEMA_VERSION,
        "run_id": run_id,
        "goal": args.goal,
        "project": project,
        "created_at": now(),
        "updated_at": now(),
        "status": "running",
        "budget": {
            "max_rounds": args.max_rounds,
            "max_retry_per_task": args.max_retry,
            "max_parallel": args.max_parallel,
            "rounds_used": 0,
        },
        "plan_review": None,
        "integration_acceptance": [],
        "integration_review": None,
        "tasks": [],
        "log": [{"ts": now(), "task": None, "event": "init", "detail": args.goal}],
    }
    path = os.path.join(run_dir, "plan.json")
    save(path, plan)
    print("run_id  %s" % run_id)
    print("计划    %s" % path)
    print("下一步  填 tasks 与 integration_acceptance，然后 python plan.py validate \"%s\"" % path)


def cmd_validate(args):
    plan = load(args.plan)
    errs = validate_plan(plan)
    if errs:
        print("校验未通过，%d 处问题：" % len(errs))
        for e in errs:
            print("  - " + e)
        sys.exit(EXIT_USAGE)
    tasks = plan["tasks"]
    checks = sum(1 for t in tasks for i in t["acceptance"] if i["type"] == "check")
    judges = sum(1 for t in tasks for i in t["acceptance"] if i["type"] == "judge")
    print("校验通过：%d 条任务，%d 条机械检查，%d 条判断项" % (len(tasks), checks, judges))
    if not plan.get("plan_review") and len(tasks) >= PLAN_REVIEW_THRESHOLD:
        print("提示：%d 条任务应先过计划评审再派单" % len(tasks))


def cmd_next(args):
    plan = load(args.plan)
    errs = validate_plan(plan)
    if errs:
        print("计划不合法，先修：")
        for e in errs:
            print("  - " + e)
        sys.exit(EXIT_USAGE)

    tasks = plan["tasks"]
    if len(tasks) >= PLAN_REVIEW_THRESHOLD:
        verdict = (plan.get("plan_review") or {}).get("verdict")
        if verdict != "pass":
            print("计划未过审（plan_review.verdict=%r），不许派单。先起计划评审体。" % verdict)
            sys.exit(EXIT_UNREVIEWED)

    if plan["budget"]["rounds_used"] >= plan["budget"]["max_rounds"]:
        print("轮次预算耗尽（%d/%d）" % (plan["budget"]["rounds_used"], plan["budget"]["max_rounds"]))
        sys.exit(EXIT_BUDGET)

    ready = ready_tasks(plan)
    if ready:
        if not plan.get("host_capability"):
            print("# 未记录探针，派单前先验纪律隔离：plan.py probe <plan.json> --mode A --result pong")
        picked = ready if args.all else ready[:1]
        picked = picked[: plan["budget"]["max_parallel"]]
        for t in picked:
            print("%s\t%s" % (t["id"], t["title"]))
        sys.exit(EXIT_OK)

    if all(t["status"] in DONE_STATUS for t in tasks):
        if (plan.get("integration_review") or {}).get("verdict") != "pass":
            print("所有任务已完成，待集成评审")
            sys.exit(EXIT_INTEGRATION)
        print("done")
        sys.exit(EXIT_OK)

    blocked = [t["id"] for t in tasks if t["status"] == "blocked"]
    if blocked:
        print("无任务可派，阻塞：%s" % ", ".join(blocked))
        sys.exit(EXIT_BLOCKED)

    leaked = [t["id"] for t in tasks if t["status"] == "failed"
              and t.get("attempts", 0) >= plan["budget"]["max_retry_per_task"]]
    if leaked:
        print("状态泄漏：%s 重试已耗尽却仍是 failed，应转 blocked" % ", ".join(leaked))
        sys.exit(EXIT_LEAK)

    print("none")
    sys.exit(EXIT_OK)


def cmd_probe(args):
    plan = load(args.plan)
    mode = (args.mode or "").strip().upper()
    result = (args.result or "").strip()

    if mode not in ("A", "B", "C", "D", "E"):
        die("档位只能是 A/B/C/D/E，见 SKILL.md §9")
    if not result:
        die("必须给 --result，写子代理的实际反应（通过就写 pong，否则写它做了什么）")

    passed = result.lower() == "pong"
    if mode in ("A", "B"):
        if not passed:
            # 不写盘：失败状态若被记录，next 会以为隔离已验证，反而放过派单
            print("探针未通过：子代理回的是 %r，不是 PONG。" % result)
            print("说明纪律已下行，%s 档不成立。按 SKILL.md §9 降档或换入口，不要继续派单。" % mode)
            sys.exit(EXIT_PROBE)

    plan["host_capability"] = {
        "mode": mode,
        "probe": {"at": now(), "result": result},
    }
    save(args.plan, plan)

    if mode in ("A", "B"):
        print("%s 档，探针通过（%s）" % (mode, result))
        sys.exit(EXIT_OK)

    if mode == "C":
        print("C 档已记录：所有入口都会继承纪律，有子代理等于没有。按 D 档执行，回执标注「同上下文，非独立评审」。")
        sys.exit(EXIT_OK)

    print("%s 档已记录：本 run 无独立上下文，回执必须标注「同上下文，非独立评审」。" % mode)
    sys.exit(EXIT_OK)


def cmd_record(args):
    plan = load(args.plan)
    review = checks = None
    if args.review:
        review = load(args.review)
    if args.checks:
        checks = load(args.checks)
        if not isinstance(checks, list):
            die("--checks 文件的顶层必须是数组")
    do_record(plan, args.plan, args.task, args.event, review, checks, args.note or "")
    t = by_id(plan)[args.task]
    print("%s → %s（attempts %d，plan.status %s）" % (args.task, t["status"], t["attempts"], plan["status"]))


def cmd_status(args):
    plan = load(args.plan)
    tasks = plan["tasks"]
    total = len(tasks)
    tally = {}
    for t in tasks:
        tally[t["status"]] = tally.get(t["status"], 0) + 1
    done = sum(tally.get(k, 0) for k in DONE_STATUS)
    bar = "".join("█" if i < done else "░" for i in range(total)) if total else ""

    derived = json.loads(json.dumps(plan))
    recompute_status(derived)
    stale = derived["status"] != plan.get("status") and plan.get("status") != "aborted"

    print("目标    %s" % plan.get("goal"))
    print("run     %s" % plan.get("run_id"))
    print("进度    %s  %d/%d" % (bar, done, total))
    print("状态    %s%s" % (derived["status"],
                            "   ← 文件里记的是 %r，已漂移" % plan.get("status") if stale else ""))
    print("预算    %d/%d 轮，单任务重试上限 %d"
          % (plan["budget"]["rounds_used"], plan["budget"]["max_rounds"],
             plan["budget"]["max_retry_per_task"]))
    if tally:
        print("分布    " + "  ".join("%s=%d" % kv for kv in sorted(tally.items())))
    hc = plan.get("host_capability") or {}
    if hc:
        probe = hc.get("probe") or {}
        print("隔离    %s 档，探针 %r（%s）"
              % (hc.get("mode", "?"), probe.get("result", ""), probe.get("at", "")))
    else:
        print("隔离    未记录 ← 派单前先跑 probe")
    for t in tasks:
        if t["status"] == "blocked":
            print("阻塞    %s %s%s" % (t["id"], t["title"], ("（%s）" % t["notes"]) if t.get("notes") else ""))
    ready = ready_tasks(plan)
    if ready:
        print("可派    " + ", ".join(t["id"] for t in ready))
    integ = plan.get("integration_review") or {}
    print("集成    %s" % (integ.get("verdict") or "待评审"))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser(prog="plan.py", description="orchestrator 状态机")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="建 run 目录与 plan.json")
    p.add_argument("--project", required=True)
    p.add_argument("--goal", required=True)
    p.add_argument("--max-rounds", type=int, default=30)
    p.add_argument("--max-retry", type=int, default=2)
    p.add_argument("--max-parallel", type=int, default=3)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("validate", help="校验计划结构")
    p.add_argument("plan")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("next", help="打印下一条（或全部就绪）可执行任务")
    p.add_argument("plan")
    p.add_argument("--all", action="store_true")
    p.set_defaults(func=cmd_next)

    p = sub.add_parser("record", help="记录一次状态转移")
    p.add_argument("plan")
    p.add_argument("--task", required=True)
    p.add_argument("--event", required=True,
                   choices=["dispatch", "pass", "fail", "block", "skip"])
    p.add_argument("--review")
    p.add_argument("--checks")
    p.add_argument("--note")
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("probe", help="记录探针结果与隔离档位（派单前必做）")
    p.add_argument("plan")
    p.add_argument("--mode", required=True, help="A/B/C/D/E，见 SKILL.md §9")
    p.add_argument("--result", required=True, help="子代理的实际反应；通过就写 pong")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("status", help="进度摘要")
    p.add_argument("plan")
    p.set_defaults(func=cmd_status)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
