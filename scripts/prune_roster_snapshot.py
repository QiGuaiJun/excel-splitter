# -*- coding: utf-8 -*-
"""清理 roster_snapshot 历史快照：最近 N 天最多保留 K 条，超出的先 gzip 归档再删行。

背景（2026-12-28 认知审计阶段 0）：roster_snapshot 每次源文件检测/治理前都整份 JSON 落库，
无任何清理逻辑；2026-12-07 ~ 12-28 已累积 234 条 / 约 465MB，是库中最大单表。

策略：快照时间在最近 `--days` 天内、且按快照ID倒序的最近 `--keep` 条保留；
其余（含超龄的）全部导出到 `--archive-dir` 下的 `.jsonl.gz`（一行一条，
保留 快照ID/快照时间/触发来源/行数/数据JSON），校验归档行数无误后才 DELETE。
默认 dry-run，只有加 `--apply` 才真正归档+删除；`--optimize` 额外回收表空间。

用法：
    python scripts/prune_roster_snapshot.py                # 预演，只打印将删除多少条/多大
    python scripts/prune_roster_snapshot.py --apply        # 归档 + 删除
    python scripts/prune_roster_snapshot.py --apply --optimize
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_KEEP = 50
DEFAULT_DAYS = 30
DEFAULT_ARCHIVE_DIR = r"D:\backup\roster_snapshot_archive"


def plan_retention(rows, keep=DEFAULT_KEEP, days=DEFAULT_DAYS, now=None):
    """rows: [{快照ID, 快照时间, 触发来源, 行数}]。

    返回 (keep_ids, drop_ids)。规则：只保留「最近 days 天内」且按 快照ID 倒序的前 keep 条；
    超龄的、超出 keep 的全部 drop。
    """
    now = now or datetime.now()
    cutoff = now - timedelta(days=days)
    ordered = sorted(rows, key=lambda r: r["快照ID"], reverse=True)
    keep_ids, drop_ids = [], []
    for r in ordered:
        t = r.get("快照时间")
        if len(keep_ids) < int(keep) and (t is None or t >= cutoff):
            keep_ids.append(r["快照ID"])
        else:
            drop_ids.append(r["快照ID"])
    return keep_ids, drop_ids


def archive_ids(cur, ids, out_path):
    """把指定快照逐条读 JSON 写入 gzip jsonl；逐条读取避免一次性把几百 MB 装进内存。"""
    n = 0
    with gzip.open(out_path, "wt", encoding="utf-8", compresslevel=6) as f:
        for sid in ids:
            cur.execute(
                "SELECT 快照ID, 快照时间, 触发来源, 行数, 数据JSON FROM roster_snapshot WHERE 快照ID=%s",
                (sid,))
            row = cur.fetchone()
            if not row:
                continue
            rec = dict(row)
            t = rec.get("快照时间")
            if hasattr(t, "strftime"):
                rec["快照时间"] = t.strftime("%Y-%m-%d %H:%M:%S")
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    return n


def count_gzip_lines(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return sum(1 for _ in f)


def run(keep=DEFAULT_KEEP, days=DEFAULT_DAYS, archive_dir=DEFAULT_ARCHIVE_DIR,
        apply=False, optimize=False, now=None, conn=None):
    from db.memberworkbench import get_mw_connection

    own = conn is None
    conn = conn or get_mw_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 快照ID, 快照时间, 触发来源, 行数 FROM roster_snapshot ORDER BY 快照ID DESC")
        rows = cur.fetchall()
        keep_ids, drop_ids = plan_retention(rows, keep=keep, days=days, now=now)
        print("roster_snapshot 共 %d 条：保留 %d 条，待归档删除 %d 条" % (len(rows), len(keep_ids), len(drop_ids)))
        if not drop_ids:
            return {"total": len(rows), "kept": len(keep_ids), "dropped": 0, "archive": ""}
        if not apply:
            print("（dry-run，未改动；加 --apply 才会归档并删除）")
            return {"total": len(rows), "kept": len(keep_ids), "dropped": len(drop_ids), "archive": ""}

        os.makedirs(archive_dir, exist_ok=True)
        stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
        out = os.path.join(archive_dir, "roster_snapshot_drop_%s.jsonl.gz" % stamp)
        n = archive_ids(cur, drop_ids, out)
        if n != len(drop_ids):
            raise RuntimeError("归档行数不符：计划 %d，实际 %d（未删除任何行）" % (len(drop_ids), n))
        cnt = count_gzip_lines(out)
        if cnt != n:
            raise RuntimeError("归档校验失败：gzip 可读行数 %d != %d（未删除任何行）" % (cnt, n))
        print("已归档 %d 条 → %s（%.1f MB）" % (n, out, os.path.getsize(out) / 1024 / 1024))

        cur.executemany("DELETE FROM roster_snapshot WHERE 快照ID=%s", [(sid,) for sid in drop_ids])
        conn.commit()
        print("已删除 %d 条旧快照" % len(drop_ids))
        if optimize:
            try:
                conn.autocommit(True)
                cur.execute("OPTIMIZE TABLE roster_snapshot")
                cur.fetchall()
                cur.execute("ANALYZE TABLE roster_snapshot")
                cur.fetchall()
                print("已 OPTIMIZE + ANALYZE roster_snapshot 回收表空间")
            except Exception as exc:  # noqa: BLE001
                print("[警告] OPTIMIZE 失败（数据已删，表空间会在后续重建时回收）：%s" % exc)
        return {"total": len(rows), "kept": len(keep_ids), "dropped": n, "archive": out}
    finally:
        if own:
            conn.close()


def main():
    ap = argparse.ArgumentParser(description="清理 roster_snapshot 历史快照（归档后删除）")
    ap.add_argument("--keep", type=int, default=DEFAULT_KEEP, help="最近 N 天最多保留条数（默认 %d）" % DEFAULT_KEEP)
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS, help="保留窗口天数（默认 %d）" % DEFAULT_DAYS)
    ap.add_argument("--archive-dir", default=DEFAULT_ARCHIVE_DIR, help="归档目录（默认 %s）" % DEFAULT_ARCHIVE_DIR)
    ap.add_argument("--apply", action="store_true", help="真正归档并删除（默认 dry-run）")
    ap.add_argument("--optimize", action="store_true", help="删除后 OPTIMIZE TABLE 回收空间")
    a = ap.parse_args()
    run(keep=a.keep, days=a.days, archive_dir=a.archive_dir, apply=a.apply, optimize=a.optimize)


if __name__ == "__main__":
    main()
