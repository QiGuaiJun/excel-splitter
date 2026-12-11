# -*- coding: utf-8 -*-
"""memberworkbench 数仓连接管理。

统一从 api.paths_config.get_mysql_config() 读取连接参数
（支持环境变量 / config/local.json / 默认配置），不再硬编码明文密码。
"""
import pymysql
from pymysql.cursors import DictCursor

from api.paths_config import get_mysql_config


def get_mw_connection(use_dict=True):
    """获取 memberworkbench 连接。"""
    cfg = get_mysql_config()
    return pymysql.connect(
        host=cfg["host"],
        port=int(cfg["port"]),
        user=cfg["user"],
        password=cfg["password"],
        database=cfg["database"],
        charset=cfg.get("charset", "utf8mb4"),
        cursorclass=DictCursor if use_dict else pymysql.cursors.Cursor,
        autocommit=False,
    )
