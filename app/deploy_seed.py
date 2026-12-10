"""部署期演示数据播种：仅在 APP_SEED_DEMO=1 且版本表为空时执行。

为什么单独成模块：公网沙箱每次启动都是全新空库，管理员登录后若看不到任何版本，
无法演示双人复核与现场调研。但本地验证脚本依赖空库初始化，绝不能无条件播种，
因此用显式环境变量开关，把"演示填充"和"真实初始化"彻底隔离。
"""

import os                                                       # 读取 APP_SEED_DEMO 开关
import sqlite3                                                  # 类型标注数据库连接
from types import SimpleNamespace                              # 构造与 Pydantic 模型同形的服务层载荷

from app import db, service                                     # 数据库上下文与业务服务层（全部复用真实约束）
from app.config import PROJECT_ROOT                             # 项目根路径，用于解析数据库文件


def _actor(cfg: dict, actor_id: str) -> dict:
    """按账号 ID 从配置中取出身份字典，供服务层复用。

    入参:
        cfg: 全局配置，读取 security.users 身份清单。
        actor_id: 要取出的账号 ID。
    出参:
        含 actor_id/name/roles 的身份字典。
    失败时:
        账号不在清单内抛 RuntimeError，播种立即中止，避免出现无主体的审计记录。
    """
    for user in cfg["security"]["users"]:                      # 遍历身份清单
        if user["actor_id"] == actor_id:                       # 命中目标账号
            return {"actor_id": user["actor_id"],              # 返回账号 ID
                    "name": user["name"],                      # 返回显示名
                    "roles": user["roles"]}                    # 返回角色列表
    raise RuntimeError(f"演示播种缺少账号 {actor_id}")          # 明确失败，不静默跳过


def maybe_seed(cfg: dict, db_path: str) -> dict:
    """按开关与空库条件播种演示数据，制造覆盖 7 种状态的版本。

    入参:
        cfg: 全局配置，用于取身份与模型模式。
        db_path: 数据库绝对路径。
    出参:
        {"seeded": bool, "count": int}，seeded 表示本次是否真的写入。
    失败时:
        开关未开或库非空时静默跳过；播种过程中任一服务层失败会向上抛异常，
        由调用方决定是否阻断启动——这里选择不阻断，保证即使播种失败系统仍可登录使用。
    """
    if os.environ.get("APP_SEED_DEMO", "") != "1":             # 未显式开启演示播种
        return {"seeded": False, "count": 0}                   # 直接跳过，不影响启动

    with db.session(db_path) as conn:                          # 打开数据库连接
        try:                                                   # 保护查询，空库首次可能未建表
            existing = conn.execute(                           # 查已有版本数
                "SELECT COUNT(*) AS n FROM salary_change_versions"  # 统计版本
            ).fetchone()["n"]                                  # 取计数
        except sqlite3.Error:                                  # 表尚未建立
            return {"seeded": False, "count": 0}               # 跳过，交由 init_db 处理
        if existing > 0:                                       # 已有数据绝不覆盖
            return {"seeded": False, "count": existing}        # 保持幂等，重启不会重复造数

        op = _actor(cfg, "u_operator")                         # 经办人身份
        ra = _actor(cfg, "u_reviewer_a")                       # 第一复核人
        rb = _actor(cfg, "u_reviewer_b")                       # 第二复核人
        ad = _actor(cfg, "u_admin")                            # 管理员身份

        q = "核实岗位职级、绩效依据与生效月份"                  # 所有版本共用的调研问题
        answers = {"请确认调薪生效月份、绩效书面依据及员工是否知悉":  # 与 mock 模型提问一致
                   "生效月份为次月，绩效结论有书面评级表，员工已签字知悉。"}  # 现场答复内容

        def make(cents: int, reason: str) -> str:              # 内部函数：创建一个草稿版本
            data = service.create_change(                      # 调真实创建服务
                conn, cfg, op,                                 # 连接、配置、经办人
                SimpleNamespace(emp_id="E001",                # 工号（种子员工）
                                new_base_salary_cents=cents,  # 变更后金额（分）
                                reason=reason,                # 变更事由
                                research_question=q))          # 调研问题
            return data["version_id"]                          # 返回版本 ID

        def prepare(vid: str, submit: bool = True) -> None:    # 内部函数：调研+确认+可选提交
            service.run_change_research(                       # 跑真实 harness
                conn, cfg, op, vid,                            # 连接、配置、经办人、版本
                SimpleNamespace(field_answers=answers, question=None))  # 现场答复与默认问题
            service.confirm_research(                          # 人工确认调研结论
                conn, cfg, op, vid,                            # 连接、配置、经办人、版本
                SimpleNamespace(confirm=True, note="演示数据：已核对书面材料"))  # 显式确认
            if submit:                                         # 需要进入复核阶段
                service.submit_change(conn, cfg, op, vid)      # 提交复核

        def approve(vid: str, who: dict, comment: str) -> None:  # 内部函数：执行一次复核通过
            service.review_change(                             # 调真实复核服务
                conn, cfg, who, vid,                           # 连接、配置、复核人、版本
                SimpleNamespace(decision="APPROVE", comment=comment))  # 复核结论与意见

        try:                                                   # 整批播种放在单事务里
            with db.transaction(conn):                         # 开启写事务，失败整体回滚
                v = make(2200000, "年度绩效调薪（全流程完成，已生效）")  # 场景一
                prepare(v)                                     # 调研、确认、提交
                approve(v, ra, "材料齐备")                      # 第一签
                approve(v, rb, "同意")                          # 第二签
                service.effective_change(conn, cfg, ad, v,      # 管理员生效
                                         SimpleNamespace(note="演示数据生效"))

                v = make(2350000, "职级晋升调薪（双签齐备，待生效）")  # 场景二
                prepare(v)                                     # 前置流程
                approve(v, ra, "依据充分")                      # 第一签
                approve(v, rb, "同意")                          # 第二签

                v = make(2100000, "岗位调整调薪（第一签已通过）")  # 场景三
                prepare(v)                                     # 前置流程
                approve(v, ra, "待第二人复核")                  # 只签一次

                v = make(2050000, "专项奖励调薪（待第一复核人）")  # 场景四
                prepare(v)                                     # 只到待复核

                v = make(2300000, "市场调研调薪（结论已确认，待提交）")  # 场景五
                prepare(v, submit=False)                       # 只到人工确认

                make(2400000, "新员工定薪调整（草稿）")          # 场景六：草稿

                v = make(2500000, "缺少书面依据的调薪（已驳回）")  # 场景七
                prepare(v)                                     # 前置流程
                service.review_change(                         # 驳回
                    conn, cfg, ra, v,                          # 连接、配置、复核人、版本
                    SimpleNamespace(decision="REJECT", comment="缺少绩效书面依据"))  # 驳回意见
        except Exception:                                      # 播种失败不阻断系统启动
            return {"seeded": False, "count": 0}               # 空库仍可用，用户可手动创建

        total = conn.execute(                                  # 重新统计播种后的版本数
            "SELECT COUNT(*) AS n FROM salary_change_versions"  # 统计版本
        ).fetchone()["n"]                                      # 取计数
        return {"seeded": True, "count": total}                # 返回播种结果
