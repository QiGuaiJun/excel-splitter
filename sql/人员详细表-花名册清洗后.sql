-- ============================================================================
-- 人员详细表（花名册清洗合并 + 字段确认后的交付口径）
-- 库：memberworkbench    引擎：MySQL 8.0
--
-- 口径：以 dim_person 为唯一基表，LEFT JOIN 手机号 / 冲突 / 判断规则 / 修复留痕。
--       所有关联表都已先 GROUP BY 收敛成「一人一行」，因此本 SQL 行数恒等于
--       dim_person 行数，绝不因关联而放大。
--
-- 实测对账（2026-12-14 生产库）：
--   行数      5884 → 5884  ✅ 未放大
--   手机号    合计 6074 = dim_person_phone 总行数  ✅
--   冲突数    合计 568  = dim_person_conflict 总行数 ✅
--   待裁决    合计 4    = 冲突表 待裁决=1 的行数     ✅
--   填充率    姓名/业务键/部门/市场/来源表/是否健康顾问 100%；
--             手机号 99.6%、岗位角色 90.8%、在职状态 90.4%、岗位编码 76.3%、
--             门店编码 76.6%、入职时间 75.2%、离职时间 56.3%
-- ============================================================================
SELECT
    /* ---------------- 一、身份主键 ---------------- */
    p.id                                AS 人员ID,
    p.业务键                            AS 业务键,
    p.员工姓名                          AS 员工姓名,
    p.人员编号                          AS 人员编号,      -- 当前全库为空，保留列位
    p.岗位编码                          AS 岗位编码,      -- 真正的顾问编码在此（P00xxxxx）

    /* ---------------- 二、组织归属 ---------------- */
    p.所在部门                          AS 所在部门,
    p.归属市场                          AS 归属市场,
    p.岗位角色                          AS 岗位角色,
    p.门店编码                          AS 门店编码,

    /* ---------------- 三、在职状态 ---------------- */
    NULLIF(p.在职状态, '')              AS 在职状态,      -- 空串归一为 NULL
    p.入职时间                          AS 入职时间,
    p.离职时间                          AS 离职时间,
    CASE
        WHEN p.在职状态 = '在职' AND p.入职时间 IS NOT NULL
             THEN DATEDIFF(CURDATE(), p.入职时间)
        WHEN p.在职状态 = '离职' AND p.入职时间 IS NOT NULL AND p.离职时间 IS NOT NULL
             THEN DATEDIFF(p.离职时间, p.入职时间)
        ELSE NULL
    END                                 AS 在职天数,

    /* ---------------- 四、异常标志 ---------------- */
    p.是否健康顾问                      AS 是否健康顾问,   -- 1=健康顾问 0=非
    NULLIF(p.是否多部门, '')            AS 多部门异常,     -- 非空即异常（当前 6 人）
    NULLIF(p.是否信息完整, '')          AS 信息完整异常,   -- 非空即异常（当前 15 人）

    /* ---------------- 五、手机号（一人多号，汇总不放大） ---------------- */
    ph.手机号                           AS 手机号,
    ph.全部手机号                       AS 全部手机号,
    ph.手机号个数                       AS 手机号个数,

    /* ---------------- 六、治理痕迹 ---------------- */
    p.来源表                            AS 来源表,
    cf.冲突数                           AS 冲突数,
    cf.待裁决数                         AS 待裁决数,
    cf.冲突类型                         AS 冲突类型,
    df.判断规则数                       AS 判断规则数,
    fx.修复留痕数                       AS 修复留痕数,
    p.首次入库                          AS 首次入库,
    p.最后更新                          AS 最后更新

FROM dim_person p

/* ① 手机号：一人多号 → 主号取最小 id，全部号汇总成一列 */
LEFT JOIN (
    SELECT 人员ID,
           SUBSTRING_INDEX(GROUP_CONCAT(手机号 ORDER BY id SEPARATOR ','), ',', 1) AS 手机号,
           GROUP_CONCAT(手机号 ORDER BY id SEPARATOR ',')                          AS 全部手机号,
           COUNT(*)                                                                AS 手机号个数
    FROM dim_person_phone
    GROUP BY 人员ID
) ph ON ph.人员ID = p.id

/* ② 冲突：按涉及人员ID 收敛（该字段与实际 dim_person.id 100% 对得上，568/568） */
LEFT JOIN (
    SELECT 涉及人员ID,
           COUNT(*)                                                        AS 冲突数,
           SUM(待裁决 = 1)                                                 AS 待裁决数,
           GROUP_CONCAT(DISTINCT 冲突类型 ORDER BY 冲突类型 SEPARATOR ',')  AS 冲突类型
    FROM dim_person_conflict
    GROUP BY 涉及人员ID
) cf ON cf.涉及人员ID = p.id

/* ③ 判断规则：cfg_person_decision 只记姓名，无人员ID，故按姓名挂——仅作参考计数 */
LEFT JOIN (
    SELECT 识别姓名, COUNT(*) AS 判断规则数
    FROM cfg_person_decision
    WHERE 识别姓名 IS NOT NULL AND 识别姓名 <> ''
    GROUP BY 识别姓名
) df ON df.识别姓名 = p.员工姓名

/* ④ 修复留痕：log_person_fix 有人员ID，可精确挂人 */
LEFT JOIN (
    SELECT 人员ID, COUNT(*) AS 修复留痕数
    FROM log_person_fix
    WHERE 人员ID IS NOT NULL
    GROUP BY 人员ID
) fx ON fx.人员ID = p.id

ORDER BY p.归属市场, p.所在部门, p.员工姓名;


-- ============================================================================
-- 常用落地变体（按需取消注释）
-- ============================================================================

-- 【变体 A】只要在职健康顾问（对外交付最常见的口径）
-- 在上面的 SELECT 末尾、ORDER BY 之前加上：
--   WHERE p.是否健康顾问 = 1 AND p.在职状态 = '在职'
-- → 当前 4528 名健康顾问里，在职 1107 人、离职 3421 人。

-- 【变体 B】只要数据有问题的，供逐条核对
--   WHERE p.是否多部门 <> '' OR p.是否信息完整 <> ''
--      OR cf.待裁决数 > 0
--      OR p.在职状态 = '' OR p.岗位编码 = ''
--      OR ph.手机号 IS NULL

-- 【变体 C】按归属市场出人数盘点
--   SELECT p.归属市场,
--          COUNT(*)                                        AS 总人数,
--          SUM(p.在职状态 = '在职')                        AS 在职,
--          SUM(p.在职状态 = '离职')                        AS 离职,
--          SUM(p.在职状态 = '')                            AS 状态缺失,
--          SUM(p.是否健康顾问 = 1)                         AS 健康顾问数
--   FROM dim_person p
--   GROUP BY p.归属市场
--   ORDER BY 总人数 DESC;
