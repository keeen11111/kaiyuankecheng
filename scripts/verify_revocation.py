"""令牌吊销验证：证明退出登录能立即作废令牌、批量吊销生效、且旧行为不受影响。

运行方式（脚本自注入环境变量与隔离临时库，可直接跑）：
    python scripts/verify_revocation.py

覆盖点：
    1. 登录后令牌可访问业务接口；调用 logout 后同一令牌立即 401。
    2. 重复 logout 幂等，不报错。
    3. revoke_all_for_actor 批量吊销后该账号所有令牌失效，其他账号不受影响。
    4. 伪造令牌、错误口令仍按原逻辑拒绝；吊销不影响正常重新登录。
"""

import os                                                       # 注入隔离环境变量与临时库
import sys                                                      # 把项目根目录加入模块搜索路径
import tempfile                                                 # 创建临时数据库目录
from pathlib import Path                                        # 解析项目根目录

PROJECT_ROOT = Path(__file__).resolve().parent.parent           # 项目根目录：scripts/ 的上一级
sys.path.insert(0, str(PROJECT_ROOT))                           # 保证直接运行时能 import app 包

os.environ.update({                                             # 注入 mock 模式的隔离环境
    "APP_TOKEN_SECRET": "revocation-verify-secret",             # HMAC 签名密钥
    "APP_PIN_OPERATOR": "OP",                                   # 经办人口令
    "APP_PIN_REVIEWER_A": "RA",                                 # 复核甲口令
    "APP_PIN_REVIEWER_B": "RB",                                 # 复核乙口令
    "APP_PIN_ADMIN": "ADM",                                     # 管理员口令
    "APP_LLM_MODE": "mock",                                     # 离线模型模式
    "APP_DB_PATH": str(Path(tempfile.mkdtemp()) / "revoke.db"), # 隔离临时库
})

from fastapi.testclient import TestClient                        # 进程内测试客户端

from app.config import load_config                              # 读取配置，供批量吊销调用
from app.main import app                                        # 被测应用
from app.security import revoke_all_for_actor                   # 按账号批量吊销

RESULTS: list[tuple[str, bool]] = []                            # 全局结果列表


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


def login(client: TestClient, actor: str, pin: str) -> str:
    """登录并返回 Bearer 令牌。

    入参:
        client: 测试客户端。
        actor: 账号 ID。
        pin: 口令。
    出参:
        "Bearer xxx" 形式的请求头值。
    失败时:
        登录失败时返回空头，由调用方断言失败。
    """
    r = client.post("/api/v1/auth/token", json={"actor_id": actor, "pin": pin})  # 签发令牌
    return "Bearer " + r.json()["data"]["token"] if r.status_code == 200 else ""  # 返回头值


def main() -> None:
    """执行全部吊销断言。

    入参:
        无显式入参，环境变量已在模块顶部注入。
    出参:
        无返回值，全部通过打印 ALL PASS。
    失败时:
        以退出码 1 结束进程。
    """
    with TestClient(app) as client:                              # 启动应用生命周期
        op = login(client, "u_operator", "OP")                   # 经办人令牌
        check("登录后可访问业务接口", client.get("/api/v1/changes", headers={"Authorization": op}).status_code == 200,  # 断言
              "HTTP=200")                                        # 详情

        out = client.post("/api/v1/auth/logout", headers={"Authorization": op})  # 退出登录
        check("退出接口返回成功", out.status_code == 200 and out.json()["data"]["revoked"] is True,  # 断言确实吊销
              f"HTTP={out.status_code}")                         # 详情
        check("退出后令牌立即失效", client.get("/api/v1/changes", headers={"Authorization": op}).status_code == 401,  # 关键断言
              "HTTP=401")                                        # 详情
        again = client.post("/api/v1/auth/logout", headers={"Authorization": op})  # 同一令牌已失效，再次退出
        check("重复退出被拒绝", again.status_code == 401,        # 令牌已吊销，请求根本进不来
              f"HTTP={again.status_code}")                       # 详情

        # 批量吊销：管理员账号签两个令牌，批量吊销后都失效；经办人新令牌不受影响
        cfg = load_config()                                      # 读取配置
        ad1 = login(client, "u_admin", "ADM")                    # 管理员令牌 1
        ad2 = login(client, "u_admin", "ADM")                    # 管理员令牌 2
        n = revoke_all_for_actor(cfg, "u_admin")                 # 批量吊销管理员会话
        check("批量吊销返回条数正确", n >= 2, f"吊销={n}条")      # 断言
        check("批量吊销后令牌1失效", client.get("/api/v1/changes", headers={"Authorization": ad1}).status_code == 401,  # 断言
              "HTTP=401")                                        # 详情
        check("批量吊销后令牌2失效", client.get("/api/v1/changes", headers={"Authorization": ad2}).status_code == 401,  # 断言
              "HTTP=401")                                        # 详情
        op2 = login(client, "u_operator", "OP")                  # 经办人重新登录（不受管理员吊销影响）
        check("其他账号不受影响", client.get("/api/v1/changes", headers={"Authorization": op2}).status_code == 200,  # 断言
              "HTTP=200")                                        # 详情

        bad = client.post("/api/v1/auth/token", json={"actor_id": "u_admin", "pin": "wrong"})  # 错误口令
        check("错误口令仍被拒绝", bad.status_code == 401,        # 向后兼容断言
              f"HTTP={bad.status_code}")                         # 详情
        forged = client.get("/api/v1/changes", headers={"Authorization": "Bearer aaa.bbb"})  # 伪造令牌
        check("伪造令牌仍被拒绝", forged.status_code == 401,      # 向后兼容断言
              f"HTTP={forged.status_code}")                      # 详情

    passed = sum(1 for _, c in RESULTS if c)                      # 统计通过数
    total = len(RESULTS)                                         # 总数
    print(f"\n总计 {total} 项，通过 {passed} 项，失败 {total - passed} 项")  # 汇总
    if passed == total:                                          # 全通过
        print("[verify_revocation] ALL PASS")                    # 成功标记
    else:                                                        # 有失败
        raise SystemExit(1)                                      # 非零退出


if __name__ == "__main__":                                       # 脚本入口
    main()                                                       # 执行
