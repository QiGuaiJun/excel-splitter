# -*- coding: utf-8 -*-
"""初始化 memberworkbench 数仓（幂等，安全可重复执行）。

用法：
    python -m db.init_memberworkbench
"""
import os
import sys
import pymysql

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from api.paths_config import BASE_DIR, get_mysql_config


SCHEMA_PATH = os.path.join(BASE_DIR, "db", "memberworkbench_schema.sql")


def _split_sql_statements(sql_text: str) -> list[str]:
    lines = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        lines.append(line)
    cleaned = "\n".join(lines)
    return [stmt.strip() for stmt in cleaned.split(";") if stmt.strip()]


def init_memberworkbench(cfg: dict | None = None) -> dict:
    """确保 memberworkbench 库及全部正式表存在，返回初始化摘要。"""
    db_cfg = dict(cfg or get_mysql_config())
    db_name = db_cfg["database"]

    conn = pymysql.connect(
        host=db_cfg["host"],
        port=int(db_cfg["port"]),
        user=db_cfg["user"],
        password=db_cfg["password"],
        charset=db_cfg.get("charset", "utf8mb4"),
        autocommit=True,
    )
    executed = 0
    try:
        with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
            sql_text = f.read()
        if db_name != "memberworkbench":
            sql_text = sql_text.replace("`memberworkbench`", f"`{db_name}`")

        with conn.cursor() as cur:
            for stmt in _split_sql_statements(sql_text):
                cur.execute(stmt)
                executed += 1
            cur.execute("SHOW TABLES")
            tables = [r[0] for r in cur.fetchall()]
    finally:
        conn.close()

    return {"database": db_name, "statements": executed, "tables": tables}


if __name__ == "__main__":
    res = init_memberworkbench()
    print(f"已初始化数据库 {res['database']}：执行 {res['statements']} 条语句，现有 {len(res['tables'])} 张表。")
