"""登录安全专项验证：证明免登录后门已删除、输错口令无法进入系统。

运行方式（脚本自注入环境变量与隔离临时库，可直接跑）：
    python scripts/verify_login.py

覆盖点：
    1. /api/v1/auth/demo 免登录接口已彻底移除（404），前端不再有任何自动登录路径。
    2. 输错口令（含各种猜测）全部 401，拿不到令牌，进不了任何业务接口。
    3. 正确口令才能签发令牌，且令牌能访问受保护接口（Bearer 头与 query 双通道）。
    4. 根路径跳转到 /ui 时保留 sharecode 查询串，公网分享链接不被鉴权层拦成 403。
    5. 前端源码不含 demo 自动登录调用，密码显隐按钮有可见样式，且前端在 URL 上附带令牌后备通道。
"""

import os                                                       # 注入隔离环境变量
import sys                                                      # 把项目根目录加入模块搜索路径
import tempfile                                                 # 创建临时数据库目录
from pathlib import Path                                        # 读取前端源码做静态断言

PROJECT_ROOT = Path(__file__).resolve().parent.parent           # 项目根目录：scripts/ 的上一级
sys.path.insert(0, str(PROJECT_ROOT))                           # 保证直接运行时能 import app 包

os.environ.update({                                             # 注入本脚本专用环境变量，避免污染真实环境
    "APP_TOKEN_SECRET": "login-verify-secret",                  # HMAC 签名密钥
    "APP_PIN_OPERATOR": "RIGHT_OP",                             # 经办人正确口令
    "APP_PIN_REVIEWER_A": "RIGHT_A",                            # 复核甲正确口令
    "APP_PIN_REVIEWER_B": "RIGHT_B",                            # 复核乙正确口令
    "APP_PIN_ADMIN": "RIGHT_ADMIN",                             # 管理员正确口令
    "APP_LLM_MODE": "mock",                                     # 离线模型模式
    "APP_DB_PATH": str(Path(tempfile.mkdtemp()) / "login.db"),  # 隔离临时库
})

from fastapi.testclient import TestClient                        # 进程内测试客户端

from app.main import app                                        # 被测应用


def check(name: str, cond: bool, detail: str = "") -> None:
    """打印单项断言结果并累计。

    入参:
        name: 用例名称。
        cond: 断言布尔值，True 为通过。
        detail: 补充说明，打印在名称后。
    出参:
        无返回值，仅打印；失败时不抛异常，由 main 汇总退出码。
    失败时:
        不抛异常，用全局 RESULTS 记录失败，供 main 判定整体结果。
    """
    RESULTS.append((name, cond))                                # 记录结果
    print(("PASS " if cond else "FAIL ") + name + (("  " + detail) if detail else ""))  # 打印


RESULTS: list[tuple[str, bool]] = []                            # 全局结果列表


def main() -> None:
    """执行全部登录安全断言。

    入参:
        无显式入参，环境变量已在模块顶部注入。
    出参:
        无返回值，全部通过打印 ALL PASS，否则打印失败数。
    失败时:
        以退出码 1 结束进程，方便 CI 或链式命令感知失败。
    """
    with TestClient(app) as client:                              # 启动应用生命周期
        # 1. 免登录后门必须已删除
        r = client.get("/api/v1/auth/demo")                      # 请求已删除的免登录接口
        check("免登录接口已删除(404)", r.status_code == 404, f"HTTP={r.status_code}")  # 404 证明路由不存在

        # 2. 各种错误口令都不能签发令牌
        wrong_pins = ["wrong", "|", "123456", "RIGHT", "right_admin", "admin", "demo2026", "a" * 200]  # 猜测口令集合
        all_rejected = True                                     # 累计标记
        for pin in wrong_pins:                                   # 逐个尝试
            resp = client.post("/api/v1/auth/token", json={"actor_id": "u_admin", "pin": pin})  # 尝试登录
            data = resp.json()                                   # 解析响应
            ok_flag = data.get("ok") is True                     # 是否登录成功
            if ok_flag or "token" in str(data.get("data") or ""):  # 只要有一次成功或泄露令牌即判失败
                all_rejected = False                             # 标记失败
                break                                           # 立即停止
        check("错误口令全部被拒(拿不到令牌)", all_rejected, f"尝试={len(wrong_pins)}种")  # 断言

        # 3. 错误口令拿不到令牌后，业务接口仍不可访问
        protected = client.get("/api/v1/changes")                # 未带令牌访问业务接口
        check("无令牌访问业务接口被拒(401)", protected.status_code == 401,  # 断言
              f"HTTP={protected.status_code}")                   # 详情

        # 4. 正确口令才能登录
        good = client.post("/api/v1/auth/token", json={"actor_id": "u_admin", "pin": "RIGHT_ADMIN"})  # 正确口令
        token = (good.json().get("data") or {}).get("token", "")  # 取令牌
        check("正确口令签发令牌(200)", good.status_code == 200 and bool(token),  # 断言
              f"HTTP={good.status_code}")                        # 详情

        # 5. 令牌能访问受保护接口（Bearer 头通道）
        authed = client.get("/api/v1/changes", headers={"Authorization": "Bearer " + token})  # 带令牌访问
        check("令牌可访问业务接口(200)", authed.status_code == 200,  # 断言
              f"HTTP={authed.status_code}")                      # 详情

        # 5b. query 令牌后备通道：兼容剥离 Authorization 头的公开代理
        via_query = client.get("/api/v1/changes", params={"token": token})  # 不带头，仅用 query
        check("query令牌后备通道可用(200)", via_query.status_code == 200,  # 断言
              f"HTTP={via_query.status_code}")                    # 详情
        no_token = client.get("/api/v1/changes")                 # 头与 query 都不带
        check("无令牌仍被拒绝(401)", no_token.status_code == 401,  # 断言：后备通道不放宽鉴权
              f"HTTP={no_token.status_code}")                     # 详情

        # 6. 根路径跳转必须保留 sharecode，否则公网分享链接被鉴权层拦成 403
        jump = client.get("/?sharecode=DIY5KYVB4U", follow_redirects=False)  # 不跟随重定向，读取 Location
        loc = jump.headers.get("location", "")                  # 取跳转目标
        check("根路径跳转保留分享码", jump.status_code in (302, 307) and "sharecode=DIY5KYVB4U" in loc,  # 断言
              f"HTTP={jump.status_code} Location={loc}")        # 详情

    # 7. 前端静态断言：无 demo 自动登录，显隐按钮有可见样式
    html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")  # 读前端源码
    check("前端无免登录自动调用", "/api/v1/auth/demo" not in html, "源码不含 demo 接口")  # 断言
    pw_rule = [ln for ln in html.splitlines() if ".pw-toggle{" in ln]  # 找到按钮样式规则那一行
    pw_visible = bool(pw_rule) and "border:1px solid var(--pri)" in pw_rule[0] and "background:var(--pri-soft)" in pw_rule[0]  # 断言主色边框+浅底
    check("密码显隐按钮有可见样式", pw_visible, "主色边框+浅底")  # 断言
    check("前端带query令牌后备通道", "token=" in html and "encodeURIComponent(S.token)" in html,  # 断言：代理剥离头时仍可用
          "api() 在 URL 附加 token")                             # 详情

    passed = sum(1 for _, c in RESULTS if c)                     # 统计通过数
    total = len(RESULTS)                                        # 总数
    print(f"\n总计 {total} 项，通过 {passed} 项，失败 {total - passed} 项")  # 汇总
    if passed == total:                                         # 全通过
        print("[verify_login] ALL PASS")                        # 成功标记
    else:                                                       # 有失败
        raise SystemExit(1)                                     # 非零退出


if __name__ == "__main__":                                      # 脚本入口
    main()                                                      # 执行
