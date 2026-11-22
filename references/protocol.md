# 编排协议 v2

> 本文件是 `orchestrator` 的数据契约。`SKILL.md` 说"怎么做"，这里说"写成什么样才算合法"。
> 任何一方（大脑、执行体、评审体、`plan.py`）对同一字段的理解不一致，就是协议缺陷，不是执行问题。
>
> 与实现的对齐点：`scripts/plan.py` 的 `validate_plan()` 就是这个契约的可执行版本。改这里必须同步改那里，两边不一致时以脚本为准。

---

## 1. 目录与命名

```
<project>/.orchestrator/
└── runs/<run-id>/
    ├── plan.json
    ├── artifacts/
    ├── dispatch/<task-id>.md
    └── review/<task-id>.json
```

| 项 | 规则 |
|---|---|
| `<project>` | 交付物真正落地的那一层。不是技能目录，不是家目录 |
| `<run-id>` | `YYYYMMDD-HHMM-<4位十六进制>`，例如 `20261113-1430-a3f1`。同一分钟重复立项时靠随机段区分 |
| `<task-id>` | `T` + 正整数，可带一个尾字母：`T1`、`T12`、`T2a`。**编号一旦分配不再变更**（重派用 `attempts` 记，不换 id） |
| `artifacts/` | 所有任务产物。可以建子目录，但 `outputs` 里必须写完整相对路径 |
| `dispatch/` `review/` | 只追加，不覆盖。第 2 次派单写进同一文件的新小节，保留第 1 次原文 |

`.orchestrator/` 应当进项目的 `.gitignore`。状态文件是运行时数据，不是交付物。

### 评审体不得读 `review/`

这是目录约定里唯一带强制性的规则。新起的评审体如果能看到上一次的评审结论，它会以上次为锚点找证据——那是对抗式评审变成了复核。所以 `review/` 只给大脑看，**不进任何派给评审体的 prompt**。

---

## 2. 任务契约字段

| 字段 | 必填 | 类型 | 约束 | 用途 |
|---|---|---|---|---|
| `id` | ✅ | string | `T<数字>[a-z]?`，全局唯一 | 引用锚点 |
| `title` | ✅ | string | ≤30 字 | 给人看的一行标题 |
| `goal` | ✅ | string | 一句话，动词开头 | 派给执行体的"目标" |
| `depends_on` | ✅ | string[] | 可为空；元素必须存在；无环 | 依赖图 |
| `inputs` | ✅ | string[] | 可为空；相对 `runs/<id>/` | 派单"输入" |
| `outputs` | ✅ | string[] | **非空**；必须落在 `scope` 内 | 派单"必须产出"，也是评审的产物清单 |
| `scope` | ✅ | string[] | **非空**；目录或文件路径 | **允许创建/修改的范围**，范围外一律不动 |
| `acceptance` | ✅ | object[] | **非空**；见 §3 | 验收标准 |
| `status` | ✅ | enum | 见 §5 | 当前状态 |
| `attempts` | ✅ | int | ≥0 | 已派单次数 |
| `review` | ❌ | object | 最近一次评审结果，见 §6 | 打回原因来源 |
| `notes` | ❌ | string | 自由文本 | 升级给用户时的补充说明 |

### `outputs` 为什么不够，还要 `scope`

`outputs` 是**产物**，`scope` 是**可动范围**，两件事。改现有代码的任务，产物可能只是 `artifacts/t3.md` 里的一份说明，但改动散落在 `src/a.py`、`src/b.py`。只写 `outputs`，执行体不知道那几个已有文件能不能碰，只能猜；而猜错的两种结果都很难查——要么不敢改（任务做不完），要么改了范围外的东西（污染下一次评审）。

规则：**`outputs` 必须被 `scope` 覆盖**，`validate` 会检查。`scope` 写目录（`src/`）表示整棵子树，写文件表示单个文件。

---

## 3. 验收项

`acceptance` 不是字符串数组，是对象数组，每项必须声明它是**机械检查**还是**判断项**：

```json
{"no": 1, "type": "check", "cmd": "python -m pytest tests/ -q", "expect": "exit 0", "blocker": true}
{"no": 2, "type": "judge", "text": "report.md 含「风险」章节，每条标注影响范围", "blocker": true}
```

| 字段 | check | judge | 说明 |
|---|---|---|---|
| `no` | ✅ | ✅ | 正整数，任务内唯一 |
| `type` | ✅ | ✅ | `check` 或 `judge` |
| `cmd` | ✅ | — | 可直接执行的命令 |
| `expect` | — | — | 期望结果，见下 |
| `text` | — | ✅ | 可判定的陈述句 |
| `blocker` | 默认 true | 默认 true | false 时失败只记 `nit`，不阻断 |

### 两类验收项的分工

| | 谁执行 | 谁判定 | 为什么 |
|---|---|---|---|
| `check` | **大脑**跑命令 | **大脑**看退出码 | 退出码没有判断空间。让评审体跑命令，它可能幻觉输出；让执行体跑，它会自称通过 |
| `judge` | — | **评审体**看产物 | 需要读产物内容，只有评审体该看 |

这个分法省一次模型调用，也定清了"取证"和"判读"的边界：**大脑可以取证（跑只读命令），不可以判读（评价产物好坏）**。

### `expect` 的写法

| 形式 | 含义 |
|---|---|
| `exit 0` | 退出码为 0 |
| `contains:<子串>` | 输出包含该子串 |
| `absent:<子串>` | 输出不包含该子串 |
| 省略 | 等价于 `exit 0` |

### `blocker` 与两级失败

评审结果只分两档，不是三档：

- `blocker: true` 项失败 → 任务 `fail`，走重派回路
- 只有 `blocker: false` 项失败 → 任务仍可 `pass`，但失败项记进 `nits`，收口时列出

`validate` 会拒绝「所有验收项都标了 `blocker: false`」的任务——那种任务永远不会失败，等于没有验收。

### 写法分级

| 级别 | 形态 | 例子 | 建议 |
|---|---|---|---|
| A | check，命令 + 退出码 | `pytest -q` | 越多越好，可复算 |
| B | judge，结构可判 | `openapi.yaml 的 paths 下 ≥5 个端点` | 常用 |
| C | judge，边界可判 | `风险章节每条标注影响范围` | 可用 |
| D | judge，"质量好""合理" | — | **不允许** |

一条任务里 A 级占比为 0 时，说明这条任务还没想清楚，退回重拆或改成可判形式。

---

## 4. `plan.json` 完整 schema

```json
{
  "version": 2,
  "run_id": "20261113-1430-a3f1",
  "goal": "为订单服务补一套幂等下单接口并交付测试与文档",
  "project": "<项目绝对路径，仅用于拼输入输出路径>",
  "created_at": "2026-11-13T14:30:12+08:00",
  "updated_at": "2026-11-13T15:02:44+08:00",
  "status": "running",
  "budget": {
    "max_rounds": 30,
    "max_retry_per_task": 2,
    "max_parallel": 3,
    "rounds_used": 7
  },
  "plan_review": {
    "verdict": "pass",
    "blockers": [],
    "nits": ["T3 的验收偏笼统，建议补一条命令"],
    "reviewed_at": "2026-11-13T14:33:00+08:00"
  },
  "integration_acceptance": [
    {"no": 1, "type": "judge", "text": "三份产物中的接口签名互相一致", "blocker": true}
  ],
  "integration_review": null,
  "tasks": [
    {
      "id": "T1",
      "title": "梳理现有下单链路",
      "goal": "读现有下单代码，产出调用链路与幂等缺口清单",
      "depends_on": [],
      "inputs": [],
      "outputs": ["artifacts/t1-flow.md"],
      "scope": ["artifacts/"],
      "acceptance": [
        {"no": 1, "type": "judge", "text": "含「调用链路」章节，按顺序列出 ≥3 个环节", "blocker": true},
        {"no": 2, "type": "judge", "text": "含「缺口」章节，每条标注代码位置（文件:行）", "blocker": true}
      ],
      "status": "passed",
      "attempts": 1,
      "review": {
        "verdict": "pass",
        "criteria": [
          {"no": 1, "pass": true, "evidence": "t1-flow.md:12-31"},
          {"no": 2, "pass": true, "evidence": "t1-flow.md:44,51,58"}
        ],
        "failures": [],
        "unverifiable": [],
        "blocker_failed": []
      },
      "notes": ""
    }
  ],
  "log": [
    {"ts": "2026-11-13T14:31:00+08:00", "task": "T1", "event": "dispatch", "detail": "attempt 1"},
    {"ts": "2026-11-13T14:52:10+08:00", "task": "T1", "event": "pass", "detail": "attempt 1"}
  ]
}
```

### 顶层字段

| 字段 | 说明 |
|---|---|
| `version` | schema 版本，当前 `2`。字段增删必须升这个数 |
| `run_id` | 与目录名一致 |
| `goal` | 用户原话级的目标，收口时用它做对照 |
| `status` | `running` / `blocked` / `done` / `aborted`，由 §7 重算，不接受手写 |
| `budget.rounds_used` | 每派单一次 +1（含重派） |
| `plan_review` | 计划评审结果。任务数 ≥3 时必须先有 `verdict: "pass"` 才能派单 |
| `integration_acceptance` | **非空**。整体完成后验什么——单项都过但拼起来不通，是每单项评审都看不见的盲区 |
| `integration_review` | 集成评审结果。`verdict == "pass"` 才算整个 run 完成 |
| `host_capability` | 隔离档位与探针结果，**只在 `probe` 通过时写入**。缺失时 `next` 会提示、`status` 显示「未记录」 |
| `log` | 只追加。`record` 时自动写，不接受手补 |

### `budget`

| 字段 | 默认 | 作用 |
|---|---|---|
| `max_rounds` | 30 | 总派单次数上限 |
| `max_retry_per_task` | 2 | 单任务派单次数上限；设 1 会没有任何重派机会，`validate` 要求在 `plan_review.nits` 写明理由才放行 |
| `max_parallel` | 3 | 一次最多并行派几条 |

并行只在任务之间**没有依赖**时可用，由 `next --all` 给出候选。`max_parallel` 存在的理由不是省钱，是**并发写文件会互相覆盖**：两个执行体的 `scope` 有交集时并行就是事故，所以并行派单前必须确认 `scope` 互斥。

### `host_capability`

记录这一次 run 到底在什么隔离条件下跑。**没有它，事后无法判断这批产物是不是真的被独立验过。**

```json
"host_capability": {
  "mode": "A",
  "probe": {"at": "2026-11-13T23:10:39+08:00", "result": "PONG"}
}
```

| 字段 | 说明 |
|---|---|
| `mode` | `A`/`B`/`C`/`D`/`E`，档位定义见 `SKILL.md` §9 |
| `probe.result` | 子代理的实际反应原文。通过才允许写 `pong` |

三条约束：

1. **只在 A/B 档探针通过时写入。** 探针失败不写盘——失败状态一旦落盘，`next` 会误以为隔离已验证，反而放过派单。
2. **D/E 档也写**，`probe.result` 写实际原因（如 `"无子代理"`）。没有记录和有记录但降档，是两件不同的事。
3. **收口报告必须引用它。** P7 要说清"这批东西是在什么条件下验的"，D 档的回执必须带「同上下文，非独立评审」。

`validate` 不强制这个字段（否则 D 档和无子代理场景无法启动），但 `next` 会在缺失时打印提示。

---

## 5. 任务状态机

| 当前 | 事件 | 下一个 | 附加动作 |
|---|---|---|---|
| `pending` | `dispatch` | `running` | `attempts += 1`，`rounds_used += 1` |
| `failed` | `dispatch` | `running` | 同上 |
| `running` | `pass` | `passed` | 写入 `review`；若有 blocker 项未过则转 `failed` |
| `running` | `fail` | `failed` 或 `blocked` | 写入 `review`；见 §8 两个升级条件 |
| `pending` \| `failed` \| `blocked` | `skip` | `skipped` | 人工裁定跳过；**从 `blocked` 转出必须带 `--note`** 写清裁定人与去向（转人工/取消） |
| 任意（除 `passed`） | `block` | `blocked` | 人工判定做不下去 |

`blocked → skip` 是真实存在的路径：任务因环境能力缺失被判 `blocked`，用户裁定「这条转人工、本期不做」。写代码时 `skip` 只拒绝 `passed`，协议这里曾写「只允许 pending/failed」，两边不一致。以脚本为准，协议已对齐：允许 blocked→skip，但 note 必填，不能让阻塞事实无声消失。

`judging` 是一个**可选**的中间态：执行体已返回、大脑正在跑 check 并等评审体时，可以停留在 `running`，也可以显式转 `judging` 方便观察。`pass`/`fail` 都接受从 `running` 或 `judging` 进入。

非法转移一律拒绝并报错，不静默修正。典型非法：

- `passed → dispatch`（已完成的任务被重派）
- `blocked → dispatch`（绕过升级直接重试）
- `passed → skip`

---

## 6. 评审对象

```json
{
  "task": "T2",
  "verdict": "fail",
  "criteria": [
    {"no": 1, "pass": true, "evidence": "artifacts/t2-idempotency.md:8"},
    {"no": 2, "pass": false, "evidence": "artifacts/t2-idempotency.md:30"}
  ],
  "failures": ["第 2 条：缺并发写入与超时重试的状态码"],
  "unverifiable": [],
  "blocker_failed": [2]
}
```

`criteria` 只覆盖 **`judge` 类型**的验收项，不覆盖 `check`（`check` 由大脑跑，结果直接写在验收项上）。条数必须与 judge 项数一致。

校验规则（`record` 时强制）：

| 规则 | 不满足时 |
|---|---|
| `record pass/fail` 且任务有 `check` 项，必须给 `--checks` | **拒绝记账**（exit 2）。漏传会让 check 项停在缺省 false，把 pass 静默记成 fail |
| `--checks` 的每条 `no` 必须对应本任务的 `check` 项 | **拒绝记账**，列出对不上的编号 |
| `criteria.no` 集合 == `judge` 项 `no` 集合，条数相等 | **拒绝记账**（exit 2）。编号写错原本只警告、实际静默判 fail，代价太大 |
| 评审 JSON 的 `task` 字段（若写）必须等于本次 `--task` | 拒绝记账 |
| 判 `pass: true` 必须带非空 `evidence` | 该条自动改判 `false` |
| `verdict` 与命令行的 `--event` 不一致 | 以事件为准，打印警告 |
| `verdict: fail` 时 `failures` 与 `unverifiable` 至少一个非空 | 评审作废，重派 |

派评审体时，prompt 里必须逐条列出 judge 项的 `no` 与原文，要求 `criteria.no` 只能填这些编号。试跑中 T2 发生过把 `criteria.no` 从 1 写成 2、任务被静默判 fail 的事故，这些硬校验就是为此加的。

`blocker_failed` 由脚本算，不由评审填——评审只负责每条对不对，哪条算阻塞是协议的事。

---

## 7. `plan.status` 重算规则

按顺序判，命中即停：

1. 用户显式叫停 → `aborted`
2. 存在 `blocked` 任务，且没有 `running` / `judging` 任务 → `blocked`
3. 所有任务都在 `passed` / `skipped`：
   - `integration_review.verdict == "pass"` → `done`
   - 否则 → `running`（**待集成评审**，不是完成）
4. 其他 → `running`

第 3 条的后半段是为了防一个具体的作弊：所有单项都过了就宣布完成，跳过集成评审。

---

## 8. 就绪判定与升级

### `next` 的判定

按任务数组顺序找满足全部的：

1. `status ∈ {pending, failed}`
2. `attempts < max_retry_per_task`
3. `depends_on` 每一条都是 `passed` / `skipped`
4. `rounds_used < max_rounds`
5. 任务数 ≥3 时，`plan_review.verdict == "pass"`

**顺序即优先级。** 大脑不许跳过 `next` 自己挑任务——想改顺序就改 `tasks` 数组，让改动落在 `plan.json` 里有迹可循。

### 退出码

| 码 | 含义 | 大脑该做什么 |
|---|---|---|
| 0 | 有任务可派，或已全部完成 | 继续 |
| 2 | 计划不合法 / 用法错误 | 修 `plan.json`，不要派单 |
| 3 | 有 `blocked`，无任务可派 | 升级给用户 |
| 4 | 状态泄漏：`failed` 但 `attempts` 已耗尽却没转 `blocked` | 报告 bug，不要重试 |
| 5 | 轮次预算耗尽 | 问用户：加预算还是收工 |
| 6 | 计划未过审 | 先起计划评审体 |
| 7 | 所有任务已完成，待集成评审 | 起集成评审体 |
| 8 | 探针未通过：纪律已下行到子代理 | 按 `SKILL.md` §9 降档或换入口。**不要重试探针**——失败是确定的 |

### 两个升级条件（`fail` 时判定，命中即转 `blocked`）

| 条件 | 判据 | 为什么直接停 |
|---|---|---|
| **无进展** | 本次 `failures` 集合与上一次**完全相同** | 同样的失败重复出现，说明原因在执行体之外——多半是验收标准写错或任务不成立。再派只是让它去猜一个猜不到的东西 |
| **重试耗尽** | `attempts >= max_retry_per_task` | 预算纪律。第 3 次还不过，值得看一眼而不是继续烧 |

无进展检测先于重试耗尽判定：**同样失败两次就停，不必等预算用完。**

---

## 9. 计划评审（`plan_review`）

任务数 ≥3 时才强制。输入只有目标与任务清单，没有执行过程。

```json
{"verdict": "pass|fail", "blockers": ["<必须改的>"], "nits": ["<建议改的>"]}
```

一个评审体过三个视角，不是三个体：

| 视角 | 要回答的问题 |
|---|---|
| **可行性** | 每条任务的 `scope` 与 `inputs` 够不够它做完？有没有任务依赖一个根本不存在的输入？ |
| **完整性** | 目标里的每个交付点，是否都有对应任务？`integration_acceptance` 覆盖到了吗？ |
| **范围** | 有没有任务在做用户没要求的事？有没有任务粒度大到执行体必须先自己再拆？ |

有 `blockers` → 回 P1 改计划，**不许带着 blocker 派单**。只有 `nits` → 记下来，继续。

这道门的作用是**在花钱执行前先审计划**。结构校验（`validate`）只能证明计划"格式合法"，证明不了"计划合理"——依赖无环、验收非空都过了，但可能整个漏掉了一个必要步骤。

---

## 10. 集成评审（`integration_review`）

所有任务 `passed` 后、宣布完成前，必做。

输入：`goal` + 全部 `outputs` 的路径 + `integration_acceptance`。
**不给**：各任务的评审结论、执行过程。

```json
{"verdict": "pass|fail",
 "criteria": [{"no": 1, "pass": true, "evidence": "t2.md:14 与 t3.md:7 签名一致"}],
 "failures": ["第 1 条：t2 定义的幂等键是字符串，t3 实现成了对象"],
 "unverifiable": []}
```

它要抓的是**单项评审结构性看不见**的那类问题：

- 两个任务对同一个概念用了不同名字
- 上游定的契约，下游实现时悄悄改了
- 每份产物单独都能自洽，拼起来跑不通
- 任务之间的边界上，有一段谁都没负责

`failures` 非空时，大脑要判断往哪回退：能定位到具体任务就重派那条（`plan.py` 不允许 `passed → dispatch`，所以要先 `--event fail` 把它改回 `failed`，并在 `notes` 写明为什么回退）；定位不到就升级给用户，附上集成评审原文。

---

## 11. 边缘情况处置

| 情况 | 处置 |
|---|---|
| 执行体返回了路径，但文件不存在 | 判 `fail`，`failures` 写「声明产物未落盘」。**不要自己去创建那个文件** |
| 执行体什么都没返回 | 判 `fail`，同上。重派时在派单里明确"返回格式" |
| 执行体越界改了 `scope` 之外的文件 | 产物照常评审，但在 `notes` 记违规；交付前必须检查越界改动是否要回滚 |
| `check` 命令本身跑不起来（环境缺依赖） | 记 `unverifiable`，判 `fail`。**不要改成 judge 绕过**——改验收标准来凑结果是最隐蔽的作弊 |
| 评审 JSON 不合法或条数不符 | 判废重评一次；再废就判 `fail` 并升级。**不许自己替评审补 JSON** |
| 执行中发现任务该拆 | 停下，改 `plan.json`：原任务拆成 `T2a`/`T2b`（新 id），原任务标 `skipped` 并 `notes` 说明。**不许在执行体里"顺便"扩大范围** |
| 用户中途改目标 | 停当前 run（标 `aborted`），新建一个 run，`notes` 记录前一个 run-id。不要在旧 plan 上改 `goal`——历史会因此失去可解释性 |
| 任务被判 `blocked` 但下游还有任务 | 下游保持 `pending`，`next` 自然跳过。不要在收口时把它们算作失败 |
| 两条任务产出同一个文件 | `validate` 会因 `outputs` 重复报错。产物必须唯一归属，否则并行会互相覆盖 |
| 两条并行任务的 `scope` 有交集 | 不要并行。`scope` 互斥是并行的前提，不是建议 |
| 会话被压缩 / 换人接手 | 读 `plan.json` 与最新一条 `log` 重建现场，不要凭记忆继续 |

---

## 12. 与实现对齐

`scripts/plan.py` 是这个协议的可执行版本。以下几条以脚本行为为准：

- `validate` 的检查项 → `validate_plan()`
- 退出码 → `cmd_next()`
- 状态转移与合法性 → `do_record()`
- 无进展与重试耗尽 → `do_record()` 里 `fail` 分支
- `plan.status` 重算 → `recompute_status()`

改协议不改脚本，等于写了一份没人执行的规范；改脚本不改协议，等于规范在骗人。两边必须同一次提交。
