# -*- coding: utf-8 -*-
"""memberworkbench（3306）数仓连接管理。

与 db/connection.py 的区别：
- db/connection.py 连的是 excel-splitter 自己的测试库（3307 excel_workbench_test）
- 本模块连的是 data-converter 自动同步进库的 memberworkbench（3306），
  里面放着 dim_* / ods_* / dwd_* / dws_* / ads_* / log_* 全部分析用表。

「分析」模块的所有读写都走这里，不复用 db/connection.py 的连接。
"""
import pymysql
from pymysql.cursors import DictCursor

# memberworkbench 连接配置（本机 MySQL 主实例）
_MW_CONFIG = {
    "host": "127.0.0.1",
    "port": 3306,
    "user": "root",
    "password": "123456",
    "database": "memberworkbench",
    "charset": "utf8mb4",
}


def get_mw_connection(use_dict=True):
    """获取 memberworkbench（3306）连接。"""
    return pymysql.connect(
        host=_MW_CONFIG["host"],
        port=_MW_CONFIG["port"],
        user=_MW_CONFIG["user"],
        password=_MW_CONFIG["password"],
        database=_MW_CONFIG["database"],
        charset=_MW_CONFIG["charset"],
        cursorclass=DictCursor if use_dict else pymysql.cursors.Cursor,
        autocommit=False,
    )
