# -*- coding: utf-8 -*-
"""Excel 智能分表脱敏工作台（本地网页版）· 入口。

数据全程只在本机处理，不上传外网。

本文件仅做应用启动与蓝图注册。所有业务逻辑在各 api/*.py 子模块中：
- api/distribute.py   数据分发（拆分/汇总/模板/Excel 上传解析）
- api/analysis.py     积分加钱购分析
- api/delivery.py     交差/交付文件
- api/desensitize.py  脱敏
- api/onekey_relation.py 一键关系（订单↔人员）
- api/qwkh.py         企微客户添加
- api/quickentry.py   快速录入
- api/roster_audit.py 花名册治理审计
- api/warehouse.py    数仓表选择/导出

历史：本文件原本 897 行，分发逻辑 600 行写在模块顶层；批次 4 把这些搬到了
api/distribute.py。本文件只用 `from api.distribute import *` 重导出
分发层会用到的纯函数（mask_* 等），保留根目录测试脚本 `from app import xxx`
的兼容性（批次 5 再清理）。
"""
import socket
import threading

from flask import Flask, jsonify, render_template

from api.analysis import bp as analysis_bp
from api.delivery import bp as delivery_bp
from api.desensitize import bp as desensitize_bp
from api.distribute import bp as distribute_bp  # noqa: F401
from api.onekey_relation import bp as onekey_relation_bp
from api.qwkh import bp as qwkh_bp
from api.quickentry import bp as quickentry_bp
from api.roster_audit import bp as roster_audit_bp
from api.warehouse import bp as warehouse_bp


app = Flask(__name__)

# 注册蓝图
app.register_blueprint(distribute_bp, url_prefix="/api")
app.register_blueprint(analysis_bp, url_prefix="/api")
app.register_blueprint(delivery_bp, url_prefix="/api")
app.register_blueprint(desensitize_bp, url_prefix="/api")
app.register_blueprint(qwkh_bp, url_prefix="/api")
app.register_blueprint(onekey_relation_bp, url_prefix="/api")
app.register_blueprint(warehouse_bp, url_prefix="/api")
app.register_blueprint(quickentry_bp, url_prefix="/api")
app.register_blueprint(roster_audit_bp, url_prefix="/api")

app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024  # 最大 512MB
app.config["TEMPLATES_AUTO_RELOAD"] = True  # 本地改模板即时生效（来自远程 UI 优化）
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # 静态资源禁用缓存，前端热刷新


# ---------------------------------------------------------------------------
# 探活：前端「服务心跳」打这个，而不是拿「上次同步时间」冒充
# ---------------------------------------------------------------------------
@app.route("/api/health")
def health():
    """返回进程存活 + memberworkbench 连通性 + data-converter 存活。"""
    from db.memberworkbench import get_mw_connection

    db_ok, db_msg = False, ""
    try:
        conn = get_mw_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                cur.fetchone()
            db_ok = True
        finally:
            conn.close()
    except Exception as e:
        db_msg = str(e)[:200]

    dc_ok = False
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.0)
        dc_ok = s.connect_ex(("127.0.0.1", 51978)) == 0
        s.close()
    except Exception:
        dc_ok = False

    from datetime import datetime
    return jsonify({
        "ok": True,
        "data": {
            "app": True,
            "db": db_ok,
            "db_error": db_msg,
            "data_converter": dc_ok,
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        },
    })


# ---------------------------------------------------------------------------
# 重新导出分发层纯函数，保留 `from app import mask_xxx / build_summary` 等
# 兼容性用法（根目录的 test_workbench.py / test_summary.py / test_four.py 等
# 直接 `import app` 然后 `A.mask_phone(...)`）。批次 5 把这些测试迁到
# tests/ 下后，会同步把 import 改成 `from api.distribute import ...`。
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 重新导出分发层 / 服务层 函数
# 批次 6 之后，业务函数实际定义在 services/；api/distribute.py 是路由层，
# 也保留重导出。本文件统一以 services 为权威源，避免依赖传递不清。
# ---------------------------------------------------------------------------
from services.masking import (  # noqa: E402, F401
    RULES,
    apply_mask,
    compile_pattern,
    mask_address,
    mask_idcard,
    mask_keep_ab,
    mask_name,
    mask_phone,
    mask_regex,
    mask_replace,
)
from services.summary_builder import build_summary, _to_num  # noqa: E402, F401
from api.distribute import (  # noqa: E402, F401
    _autofit_ws,
    _col_meta,
    _excel_row_number,
    _is_multi_value,
    _safe_filename,
    _sheet_to_df,
)


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------
def _find_free_port(preferred=18765):
    for p in [preferred] + list(range(preferred + 1, preferred + 30)):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", p))
            s.close()
            return p
        except OSError:
            s.close()
            continue
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


if __name__ == "__main__":
    import webbrowser

    port = _find_free_port(18765)
    url = f"http://127.0.0.1:{port}"
    print(f"工作台已启动：{url}")
    # 后台自动录入：盯『人员信息录入\\已录入』，实时 OCR→去重→写库→治理→移入『已完成』
    try:
        from services import auto_ingest
        auto_ingest.start()
        print("自动录入监测已挂载")
    except Exception as _e:
        print("自动录入监测启动失败：%s" % _e)
    # 数据源监测守护：data-converter(51978) 挂了（重启没拉起/被杀）就把它拉回来，
    # 避免有赞订单/企业微信/会员小票等源文件变更再次静默无人检测。
    try:
        from services import monitor_guard
        monitor_guard.start()
        print("数据源监测守护已挂载")
    except Exception as _e:
        print("数据源监测守护启动失败：%s" % _e)
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    # 本机访问，不开公网
    app.run(host="127.0.0.1", port=port, debug=False)
