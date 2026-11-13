# orchestrator

一个**只做调度**的技能：你把复杂目标交给它，它拆成任务、派到新上下文执行、起独立评审验收、不合格打回，直到整体完成。

它自己**不写交付物**，也**不认识任何具体技能**——环境里有什么技能、该不该用，由执行它的子代理自己判断。

---

## 它解决什么

单个 agent 做长任务有四个稳定失败：

| 失败 | 表现 |
|---|---|
| 上下文膨胀 | 做到第 5 步开始丢前面的约束 |
| 自查盲区 | 自己检查自己的东西，结论稳定地"没问题" |
| 无验收 | "做完了"和"做对了"之间没有证据链 |
| 无边界 | 越做越大，中途跑偏也没人拦 |

编排把这几件事拆给三套上下文：**大脑**只拆和判，**执行体**只做一件，**评审体**只验一件。

---

## 快速开始

```bash
# 1. 建 run
python scripts/plan.py init --project /path/to/project --goal "为订单服务补幂等下单接口"

# 2. 编辑 .orchestrator/runs/<run-id>/plan.json，填 tasks 与 integration_acceptance

# 3. 结构校验
python scripts/plan.py validate /path/to/project/.orchestrator/runs/<run-id>/plan.json

# 4. 取任务（退出码 6 = 计划未过审，先起计划评审体）
python scripts/plan.py next <plan.json>

# 5. 第一次派单前先过探针（每个 run 一次）：派个子代理，只让它回 "PONG"
#    templates/dispatch-probe.md
#    回了别的（拆解 / 说要派单 / 权限报错）= 纪律下行，先修预设，别继续

# 6. 派单 → 执行体返回 → 跑 check → 起评审 → 记账
#    派单时必须显式写执行预设（如 agentPreset: standard），不能依赖继承
python scripts/plan.py record <plan.json> --task T1 --event dispatch
python scripts/plan.py record <plan.json> --task T1 --event pass --review r1.json --checks c1.json

# 7. 随时看进度
python scripts/plan.py status <plan.json>
```

只依赖 Python 3.10+ 标准库。无网络、无第三方包、无外部 CLI。

**最容易踩的一坑**：宿主的子代理默认**继承父方预设**。不显式指定非编排预设，
子代理会收到你这份"你不产出交付物、只负责派单"的纪律，于是它也去派单——而嵌套深度通常卡在 1，
结果是**死锁且不报错**。详见 `SKILL.md` §1、§9，以及 `templates/dispatch-probe.md`。

---

## 目录

```
orchestrator/
├── SKILL.md                  行为准则：角色、八个阶段、拆解纪律、派单与评审规则
├── README.md                 本文件
├── references/
│   ├── protocol.md           数据契约：字段、schema、状态机、退出码、边缘情况
│   └── prior-art.md          同类 skill 对标（哪些机制是抄的，为什么）
├── scripts/
│   └── plan.py               状态机与校验，协议的可执行版本
└── templates/
    ├── executor-brief.md             派单模板
    ├── reviewer-brief.md             单任务评审模板
    └── integration-reviewer-brief.md 集成评审模板
```

---

## 八个阶段

```
P0 立项 → P1 拆解 → P2 计划评审 → P3 派单 → P4 验证 → P5 推进
                                                    ├─ 4a 取证（大脑跑 check）
                                                    └─ 4b 评审（评审体判 judge）
P6 集成评审 → P7 收口
```

三条容易被忽略、但决定成败的：

1. **P2 计划评审**在花钱执行之前。结构校验只能证明计划"格式合法"，证明不了"计划合理"。
2. **P4a 先跑机械检查再叫评审**。blocker 的 check 挂了就直接判失败，省一次模型调用。
3. **P6 集成评审**在宣布完成之前。单项都能自洽、拼起来跑不通，是单项评审的结构性盲区。

---

## 状态在哪

```
<project>/.orchestrator/runs/<run-id>/
├── plan.json      唯一状态源
├── artifacts/     产物，唯一交接通道
├── dispatch/      派单原文
└── review/        评审结果（只给大脑看，不进评审体 prompt）
```

**状态在项目里，不在技能包里**——这样技能包可以整目录拷走，且多项目不会串台。

---

## 三条硬边界

| 边界 | 违反的后果 |
|---|---|
| 大脑不写交付物、不评价产物好坏 | 实施者与评审者合一，独立评审当场失效 |
| 评审体不看过程、不看自述、不看历史评审 | 确认偏误，通过率虚高 |
| 状态只由 `plan.py record` 写 | 手改 JSON 会漏重算，`plan` 与任务状态漂移后判断全错 |

边界模糊的地方只有一处——**取证 vs 判读**：大脑可以跑只读命令拿退出码（取证），不可以读内容下结论（判读）。判据是"结论由退出码决定"还是"结论需要读内容"。

---

## 降级

宿主没有子代理能力时，在同一上下文顺序执行，但**必须在回执里标注「同上下文，非独立评审」**。降级只减隔离，不减验收标准。

用户能接受降级，不能接受被默认升级的自信。

---

## 移植

整个目录拷走即可用。为此有四条约束（改包前必读，见 `SKILL.md` §10）：零绝对路径、`runs/` 不进包、零外部依赖、`plan.py` 只吃参数路径。

---

## 不是什么

- 不是技能路由器。它不选技能，执行体自己找。
- 不是代码专用流水线。验收项可以是命令，也可以是文档结构，取决于任务。
- 不是"全自动"。计划评审、集成评审、升级点都要停在用户面前。
- 不适合一轮能做完的活。三次模型调用起，小事套上只是变慢。
