"""版本列表分页验证：证明 limit/offset 生效、越界被拒、不传参保持全量兼容。

运行方式（脚本自注入环境变量与隔离临时库，可直接跑）：
    python scripts/verify_pagination.py

覆盖点：
    1. 不传分页参数时返回全部版本（向后兼容旧前端与既有脚本）。
    2. limit 限制返回条数，offset 正确翻页，且顺序一致。
    3. limit/offset 越界返回 422 统一结构。
    4. 分页与筛选叠加时结果正确。
"""

import os                                                       # 注入隔离环境变量与临时库
import sys                                                      # 把项目根目录加入模块搜索路径
import tempfile                                                 # 创建临时数据库目录
from pathlib import Path                                        # 解析项目根目录

PROJECT_ROOT = Path(__file__).resolve().parent.parent           # 项目根目录：scripts/ 的上一级
sys.path.insert(0, str(PROJECT_ROOT))                           # 保证直接运行时能 import app 包

os.environ.update({                                             # 注入 mock 模式的隔离环境
    "APP_TOKEN_SECRET": "pagination-verify-secret",             # HMAC 签名密钥
    "APP_PIN_ADMIN": "ADM",                                     # 管理员口令
    "APP_PIN_OPERATOR": "OP",                                   # 经办人口令
    "APP_PIN_REVIEWER_A": "RA",                                 # 复核甲口令
    "APP_PIN_REVIEWER_B": "RB",                                 # 复核乙口令
    "APP_LLM_MODE": "mock",                                     # 离线模型模式
    "APP_SEED_DEMO": "1",                                       # 开启演示播种，构造多条版本用于分页
    "APP_DB_PATH": str(Path(tempfile.mkdtemp()) / "pagination.db"),  # 隔离临时库
})

from fastapi.testclient import TestClient                        # 进程内测试客户端

from app.main import app                                        # 被测应用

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


def main() -> None:
    """执行全部分页断言。

    入参:
        无显式入参，环境变量已在模块顶部注入。
    出参:
        无返回值，全部通过打印 ALL PASS。
    失败时:
        以退出码 1 结束进程。
    """
    with TestClient(app) as client:                              # 启动应用生命周期（lifespan 内按开关播种 7 条版本）
        token = client.post("/api/v1/auth/token",                # 签发管理员令牌
                            json={"actor_id": "u_admin", "pin": "ADM"}).json()["data"]["token"]  # 取令牌
        hdr = {"Authorization": "Bearer " + token}               # 请求头

        full = client.get("/api/v1/changes", headers=hdr).json()["data"]  # 不传分页，取全量
        check("不传分页返回全量", len(full) >= 7, f"全量={len(full)}条")  # 兼容旧行为

        page1 = client.get("/api/v1/changes", headers=hdr,        # 第一页，每页 3 条
                           params={"limit": 3, "offset": 0}).json()["data"]  # 取第一页
        page2 = client.get("/api/v1/changes", headers=hdr,        # 第二页
                           params={"limit": 3, "offset": 3}).json()["data"]  # 取第二页
        check("limit 限制条数", len(page1) == 3, f"第一页={len(page1)}条")  # 断言页大小
        ids_full = [v["version_id"] for v in full]                # 全量 ID 顺序
        ids_pages = [v["version_id"] for v in page1 + page2]      # 两页拼接的 ID 顺序
        check("offset 翻页顺序一致", ids_pages == ids_full[:6],   # 拼接应与全量前 6 条一致
              f"两页={len(ids_pages)}条")                          # 详情

        bad1 = client.get("/api/v1/changes", headers=hdr,         # limit 超上限
                          params={"limit": 999})                  # 越界
        check("limit 越界返回 422", bad1.status_code == 422 and bad1.json()["ok"] is False,  # 断言
              f"HTTP={bad1.status_code}")                         # 详情
        bad2 = client.get("/api/v1/changes", headers=hdr,         # offset 负数
                          params={"limit": 3, "offset": -1})      # 越界
        check("offset 负数返回 422", bad2.status_code == 422,     # 断言
              f"HTTP={bad2.status_code}")                         # 详情

        filt = client.get("/api/v1/changes", headers=hdr,         # 筛选 + 分页叠加
                          params={"status": "EFFECTIVE", "limit": 2, "offset": 0}).json()["data"]  # 取筛选页
        eff_all = [v for v in full if v["status"] == "EFFECTIVE"]  # 全量中的已生效
        check("筛选与分页叠加正确", len(filt) == min(2, len(eff_all))  # 条数正确
              and all(v["status"] == "EFFECTIVE" for v in filt),   # 状态全部匹配
              f"筛选分页={len(filt)}条")                           # 详情

    passed = sum(1 for _, c in RESULTS if c)                      # 统计通过数
    total = len(RESULTS)                                         # 总数
    print(f"\n总计 {total} 项，通过 {passed} 项，失败 {total - passed} 项")  # 汇总
    if passed == total:                                          # 全通过
        print("[verify_pagination] ALL PASS")                    # 成功标记
    else:                                                        # 有失败
        raise SystemExit(1)                                      # 非零退出


if __name__ == "__main__":                                       # 脚本入口
    main()                                                       # 执行
