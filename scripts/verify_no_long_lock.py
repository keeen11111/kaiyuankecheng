"""无长事务锁验证：证明调研的慢模型调用期间数据库写锁不被独占。

运行方式（脚本自注入环境变量与隔离临时库，可直接跑）：
    python scripts/verify_no_long_lock.py

覆盖点：
    1. 给 QwenClient.chat 注入可控延迟（模拟慢模型），在调研请求进行中，
       另一个独立写事务能在延迟窗口内成功提交，而不是被阻塞到调研结束。
    2. 调研结果仍完整（结论/轮数/会话），落库与审计链正确。
    3. 旧行为对比：若模型调用在写事务内，则并发写会被阻塞超过延迟窗口（本脚本断言未发生）。
"""

import os                                                       # 注入隔离环境变量与临时库
import sys                                                      # 把项目根目录加入模块搜索路径
import tempfile                                                 # 创建临时数据库目录
import threading                                                # 起线程模拟并发写者
import time                                                     # 计时与注入延迟
from pathlib import Path                                        # 解析项目根目录

PROJECT_ROOT = Path(__file__).resolve().parent.parent           # 项目根目录：scripts/ 的上一级
sys.path.insert(0, str(PROJECT_ROOT))                           # 保证直接运行时能 import app 包

_DB = str(Path(tempfile.mkdtemp()) / "nolock.db")               # 隔离临时库路径
os.environ.update({                                             # 注入 mock 模式的隔离环境
    "APP_TOKEN_SECRET": "nolock-verify-secret",                 # HMAC 签名密钥
    "APP_PIN_OPERATOR": "OP",                                   # 经办人口令
    "APP_PIN_REVIEWER_A": "RA",                                 # 复核甲口令
    "APP_PIN_REVIEWER_B": "RB",                                 # 复核乙口令
    "APP_PIN_ADMIN": "ADM",                                     # 管理员口令
    "APP_LLM_MODE": "mock",                                     # 离线模型模式（延迟由 monkeypatch 注入）
    "APP_DB_PATH": _DB,                                         # 隔离临时库
})

from fastapi.testclient import TestClient                        # 进程内测试客户端

from app import db, llm                                         # 数据库事务与模型客户端（用于注入延迟）
from app.main import app                                        # 被测应用

RESULTS: list[tuple[str, bool]] = []                            # 全局结果列表
DELAY = 1.2                                                      # 注入的每轮模型延迟（秒），mock 固定 3 轮


def check(name: str, cond: bool, detail: str = "") -> None:
    """打印单项断言结果并累计。

    入参:
        name: 用例名称。
        cond: 断言布尔值。
        detail: 补充说明。
    出参:
        无返回值，仅打印；失败由 main 汇总退出码。
    失败时:
        不抛异常，用全局 RESULTS 记录失败。
    """
    RESULTS.append((name, cond))                                # 记录结果
    print(("PASS " if cond else "FAIL ") + name + (("  " + detail) if detail else ""))  # 打印


def main() -> None:
    """执行无长锁断言。

    入参:
        无显式入参，环境变量已在模块顶部注入。
    出参:
        无返回值，全部通过打印 ALL PASS。
    失败时:
        以退出码 1 结束进程。
    """
    original_chat = llm.QwenClient.chat                          # 保存原始 chat 方法

    def slow_chat(self, messages):                               # 注入延迟的替代实现
        time.sleep(DELAY)                                        # 模拟慢模型的同步等待
        return original_chat(self, messages)                     # 仍走 mock 返回确定性脚本

    llm.QwenClient.chat = slow_chat                              # 打桩：所有模型调用都变慢
    try:                                                         # 保证结束后恢复
        with TestClient(app) as client:                          # 启动应用，init_db 建表
            token = client.post("/api/v1/auth/token",            # 经办人登录
                                json={"actor_id": "u_operator", "pin": "OP"}).json()["data"]["token"]  # 取令牌
            hdr = {"Authorization": "Bearer " + token}           # 请求头
            created = client.post("/api/v1/changes", headers=hdr,  # 创建一个草稿用于调研
                                  json={"emp_id": "E001", "new_base_salary_cents": 2200000,  # 工号与金额
                                        "reason": "年度绩效调薪现场取证", "research_question": "核实职级与绩效依据"})  # 事由与问题
            vid = created.json()["data"]["version_id"]          # 取版本 ID

            write_done = {"ok": False, "elapsed": 0.0}           # 并发写者结果容器
            writer_started = threading.Event()                   # 用于确认写者已启动

            def concurrent_writer():                             # 独立写事务：在模型跑的窗口里写一条审计
                writer_started.set()                             # 通知主线程写者已就绪
                t0 = time.perf_counter()                         # 计时开始
                try:                                             # 保护写操作
                    with db.session(_DB) as conn:                # 独立连接
                        with db.transaction(conn):               # 抢写锁
                            conn.execute(                        # 写一条无害的审计记录
                                "INSERT INTO audit_log(ts,actor_id,action,target,payload_hash,prev_hash,row_hash) "
                                "VALUES(?,?,?,?,?,?,?)",         # 占位符
                                (db.now_utc(), "tester", "LOCK_PROBE", "probe", "h", "p", "r"),  # 固定摘要值
                            )                                    # 插入结束
                    write_done["ok"] = True                      # 标记写成功
                except Exception:                                # 写失败（不应发生）
                    write_done["ok"] = False                     # 保持失败
                write_done["elapsed"] = time.perf_counter() - t0  # 记录耗时

            research_result: dict = {}                           # 调研请求结果容器

            def run_research_call():                             # 在线程里发调研请求（慢）
                resp = client.post(f"/api/v1/changes/{vid}/research/run",  # 调研接口
                                   headers=hdr, json={"field_answers": {}})  # 现场答复为空，走兜底
                research_result["resp"] = resp                   # 保存响应

            research_thread = threading.Thread(target=run_research_call)  # 调研线程
            research_thread.start()                              # 启动调研，模型开始慢调用（不持写锁）
            time.sleep(0.4)                                      # 等调研进入模型调用阶段
            writer_thread = threading.Thread(target=concurrent_writer)  # 写者线程
            writer_thread.start()                                # 启动并发写者
            writer_thread.join(timeout=5)                        # 等写者完成（最多 5 秒）
            research_thread.join(timeout=15)                     # 等调研完成（3 轮 × 1.2 秒 ≈ 3.6 秒）

            check("调研期间并发写未阻塞", write_done["ok"] and write_done["elapsed"] < DELAY,  # 关键断言
                  f"写耗时={write_done['elapsed']:.2f}s < 延迟={DELAY}s")  # 若旧实现会 >3.6s
            resp = research_result.get("resp")                   # 取调研响应
            ok_flag = resp is not None and resp.status_code == 200 and resp.json()["ok"] is True  # 调研成功
            check("调研结果仍完整", ok_flag,                      # 断言
                  f"HTTP={resp.status_code if resp else 'N/A'}")  # 详情
            if ok_flag:                                          # 成功时再校验关键字段
                data = resp.json()["data"]                       # 取 data
                check("结论与轮数完整", data["rounds"] == 3 and "summary" in data["conclusion"],  # 字段完整
                      f"轮数={data['rounds']}")                    # 详情
                with db.session(_DB) as conn:                    # 校验会话已落库
                    n = conn.execute("SELECT COUNT(*) AS n FROM research_sessions WHERE version_id=?",  # 查会话
                                     (vid,)).fetchone()["n"]      # 取计数
                check("调研会话已落库", n == 1, f"会话数={n}")     # 断言
    finally:                                                     # 无论成败都恢复
        llm.QwenClient.chat = original_chat                      # 还原 chat 方法，避免污染后续

    passed = sum(1 for _, c in RESULTS if c)                      # 统计通过数
    total = len(RESULTS)                                         # 总数
    print(f"\n总计 {total} 项，通过 {passed} 项，失败 {total - passed} 项")  # 汇总
    if passed == total:                                          # 全通过
        print("[verify_no_long_lock] ALL PASS")                  # 成功标记
    else:                                                        # 有失败
        raise SystemExit(1)                                      # 非零退出


if __name__ == "__main__":                                       # 脚本入口
    main()                                                       # 执行
