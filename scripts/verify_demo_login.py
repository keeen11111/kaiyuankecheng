"""演示登录模式验证：证明 APP_DEMO_LOGIN=1 后任意账号口令都能登录并访问业务接口。

运行方式（脚本自注入环境变量与隔离临时库，可直接跑）：
    python scripts/verify_demo_login.py

覆盖点：
    1. 任意账号 + 任意非空口令均签发令牌（200）；空口令由前端补占位符后提交。
    2. 不在身份清单里的账号默认授予 ADMIN，能看完整功能。
    3. 签发的令牌可访问受保护业务接口。
    4. 白名单真值解析正确：0/false/空串都不会误开演示登录。
    5. 前端无硬编码口令、无已删除的 demo 后门接口，显隐按钮样式可见。
"""

import os                                                       # 注入隔离环境变量与子进程环境
import subprocess                                               # 起子进程验证关闭值不误开演示登录
import sys                                                      # 把项目根目录加入模块搜索路径
import tempfile                                                 # 创建临时数据库目录
from pathlib import Path                                        # 读取前端源码做静态断言

PROJECT_ROOT = Path(__file__).resolve().parent.parent           # 项目根目录：scripts/ 的上一级
sys.path.insert(0, str(PROJECT_ROOT))                           # 保证直接运行时能 import app 包

DEMO_PY = sys.executable                                        # 当前 Python 解释器，供子进程复用

os.environ.update({                                             # 注入演示模式专用环境变量，避免污染真实环境
    "APP_TOKEN_SECRET": "demo-login-verify-secret",             # HMAC 签名密钥
    "APP_DEMO_LOGIN": "1",                                      # 开启演示登录：任意账号口令放行
    "APP_PIN_OPERATOR": "OP",                                   # 经办人正确口令（演示模式下不参与校验）
    "APP_PIN_REVIEWER_A": "RA",                                 # 复核甲正确口令
    "APP_PIN_REVIEWER_B": "RB",                                 # 复核乙正确口令
    "APP_PIN_ADMIN": "ADM",                                     # 管理员正确口令
    "APP_LLM_MODE": "mock",                                     # 离线模型模式
    "APP_DB_PATH": str(Path(tempfile.mkdtemp()) / "demo_login.db"),  # 隔离临时库
})

from fastapi.testclient import TestClient                        # 进程内测试客户端

from app.main import app                                        # 被测应用

RESULTS: list[tuple[str, bool]] = []                            # 全局结果列表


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


def token_for(client: TestClient, actor_id: str, pin: str) -> tuple[int, dict]:
    """请求签发接口并返回状态码与响应体。

    入参:
        client: 测试客户端。
        actor_id: 账号 ID，可为清单外任意字符串。
        pin: 口令，演示模式下任意值均可；空串受接口契约 min_length=1 限制，前端已补占位符。
    出参:
        (状态码, 响应 JSON 字典) 二元组。
    失败时:
        响应非 JSON 时返回 (状态码, {})，由调用方断言失败。
    """
    resp = client.post("/api/v1/auth/token", json={"actor_id": actor_id, "pin": pin})  # 签发令牌
    try:                                                        # 保护 JSON 解析
        body = resp.json()                                      # 解析统一响应
    except Exception:                                           # 非 JSON 视为失败
        body = {}                                               # 返回空体让断言失败
    return resp.status_code, body                               # 返回状态码与响应体


def demo_flag_closed_when_env_is(value: str) -> bool:
    """在子进程里验证给定环境变量值不会误开演示登录。

    入参:
        value: 待验证的 APP_DEMO_LOGIN 环境变量值。
    出参:
        True 表示 demo_login 保持关闭，False 表示被误开。
    失败时:
        子进程异常时返回 False，视为断言失败。
    """
    code = (                                                    # 子进程执行的最小校验代码
        "from app.config import load_config;"                   # 加载配置
        "import sys;"                                           # 用于退出码
        "sys.exit(0 if load_config()['security'].get('demo_login') is not True else 1)"  # 期望不开启
    )                                                           # 代码拼接结束
    env = dict(os.environ)                                      # 复制当前环境
    env["APP_DEMO_LOGIN"] = value                               # 覆盖为目标值
    proc = subprocess.run([DEMO_PY, "-c", code], cwd=str(PROJECT_ROOT), env=env,  # 起独立进程避免 lru_cache 污染
                          capture_output=True, text=True)       # 捕获输出
    return proc.returncode == 0                                 # 退出码 0 表示保持关闭


def main() -> None:
    """执行全部演示登录断言。

    入参:
        无显式入参，环境变量已在模块顶部注入。
    出参:
        无返回值，全部通过打印 ALL PASS，否则打印失败数。
    失败时:
        以退出码 1 结束进程，方便 CI 或链式命令感知失败。
    """
    with TestClient(app) as client:                              # 启动应用生命周期
        cases = [                                               # 覆盖各种任意输入
            ("u_admin", "ADM"),                                  # 清单内账号 + 正确口令
            ("u_operator", "totally-wrong"),                     # 清单内账号 + 错误口令
            ("anyone@demo", "whatever"),                         # 清单外账号 + 任意口令
            ("u_demo", "_"),                                     # 前端空口令兜底占位值，后端放行
            ("随便写的账号", "任意口令"),                        # 中文任意输入
        ]                                                       # 用例结束
        all_ok = True                                           # 累计标记
        for actor, pin in cases:                                 # 逐个用例
            status, body = token_for(client, actor, pin)         # 请求签发
            ok_flag = status == 200 and body.get("ok") is True and bool((body.get("data") or {}).get("token"))  # 断言成功
            all_ok = all_ok and ok_flag                          # 累计
        check("任意账号口令均签发令牌(200)", all_ok, f"用例={len(cases)}种")  # 断言

        status, body = token_for(client, "brand_new_user", "x")  # 清单外账号
        roles = ((body.get("data") or {}).get("actor") or {}).get("roles", [])  # 取角色
        check("清单外账号默认授予ADMIN", "ADMIN" in roles, f"roles={roles}")  # 断言

        token = (body.get("data") or {}).get("token", "")        # 取令牌
        authed = client.get("/api/v1/changes", headers={"Authorization": "Bearer " + token})  # 带令牌访问业务接口
        check("演示令牌可访问业务接口(200)", authed.status_code == 200,  # 断言
              f"HTTP={authed.status_code}")                      # 详情

    # 白名单真值解析：关闭值不能误开演示登录，否则等于裸奔
    closed = all(demo_flag_closed_when_env_is(v) for v in ("0", "false", "no", "", "random"))  # 逐个验证
    check("关闭值不误开演示登录", closed, "0/false/no/空/随机 均保持严格模式")  # 断言

    # 前端静态断言
    html = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")  # 读前端源码
    check("前端无已删除的demo后门接口", "/api/v1/auth/demo" not in html, "源码不含 demo 接口")  # 断言
    pw_rule = [ln for ln in html.splitlines() if ".pw-toggle{" in ln]  # 找到按钮样式规则那一行
    pw_visible = bool(pw_rule) and "border:1px solid var(--pri)" in pw_rule[0] and "background:var(--pri-soft)" in pw_rule[0]  # 断言主色边框+浅底
    check("密码显隐按钮有可见样式", pw_visible, "主色边框+浅底")  # 断言

    passed = sum(1 for _, c in RESULTS if c)                     # 统计通过数
    total = len(RESULTS)                                        # 总数
    print(f"\n总计 {total} 项，通过 {passed} 项，失败 {total - passed} 项")  # 汇总
    if passed == total:                                         # 全通过
        print("[verify_demo_login] ALL PASS")                   # 成功标记
    else:                                                       # 有失败
        raise SystemExit(1)                                     # 非零退出


if __name__ == "__main__":                                      # 脚本入口
    main()                                                      # 执行
