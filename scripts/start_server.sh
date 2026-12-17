#!/usr/bin/env bash
# 公网部署启动脚本：由发布沙箱以 bash scripts/start_server.sh 执行。
# 为什么用脚本而不是把命令塞进发布配置：环境变量必须真实注入进程，
# 而 config.yaml 只保留 ${ENV_VAR} 占位符，密钥与口令不写进任何 Python 源码。
set -e                                                          # 任一步失败立即退出，避免带病启动

export PORT="${PORT:-8000}"                                     # 沙箱注入的公网端口，未注入时本地默认 8000
export APP_TOKEN_SECRET="zhuxinrong-demo-secret-2026"           # HMAC 签名密钥（演示值；生产必须改为秘密注入）
export APP_PIN_OPERATOR="demo2026"                              # 经办人口令（演示值）
export APP_PIN_REVIEWER_A="demo2026"                            # 第一复核人口令（演示值）
export APP_PIN_REVIEWER_B="demo2026"                            # 第二复核人口令（演示值）
export APP_PIN_ADMIN="demo2026"                                 # 管理员口令（演示值）
export APP_LLM_MODE="mock"                                      # 公网无本地千问，强制 mock，杜绝任何外部模型调用
export APP_SEED_DEMO="1"                                        # 空库首次启动自动播种演示版本，保证登录后有看板
export APP_DEMO_LOGIN="1"                                       # 演示登录：公网放开任意账号口令，评审无需记忆口令即可进入看板

exec python -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"  # 绑定全部网卡并监听沙箱指定端口
