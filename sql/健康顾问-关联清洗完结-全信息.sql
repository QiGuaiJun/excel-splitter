-- ============================================================================
-- 关联清洗完结后 · 健康顾问全信息查询
-- 库：memberworkbench    引擎：MySQL 8.0
-- 用途：把「一键关系（okrel）」清洗关联的最终结论，与健康顾问的人事身份、
--       联系方式、以及订单本身，合并成一张可交付的宽表。
--
-- 已验证（2026-12-14，生产库实跑）：
--   基线 ads_onekey_relation_result = 9507 行 → 本 SQL 输出 9507 行，行数不放大。
--   顾问身份填充：所在部门/归属市场/业务键 6221、在职状态 6201、顾问手机号 6200、
--                 门店编码 5187、入职时间 4396、顾问编码 5960（共 9507 行）。
-- ============================================================================
SELECT
    /* ---------------- 一、关联结论（清洗完结点） ---------------- */
    o.批次号                              AS 关联批次,
    o.订单号                              AS 订单号,
    o.匹配层                              AS 命中层级,          -- ads/小票/花名册/空
    o.健康值                              AS 健康值,            -- 0~100 可信度
    o.健康值原因                          AS 健康值原因,
    o.购买属性                            AS 购买属性,          -- 自购/顾客/空
    o.是否人工干预                        AS 是否人工干预,
    o.来源手机号                          AS 命中手机号,

    /* ---------------- 二、健康顾问身份 ---------------- */
    o.健康顾问                            AS 健康顾问姓名,
    COALESCE(NULLIF(o.人员编码, ''), p.岗位编码, t.顾问编码) AS 顾问编码,
    CASE
        WHEN o.健康顾问 = ''                            THEN '未归属'
        WHEN NULLIF(o.人员编码, '') IS NOT NULL         THEN '编码直连'
        WHEN p.id IS NOT NULL AND t.姓名数 = 1          THEN '姓名唯一命中'
        WHEN p.id IS NOT NULL AND t.姓名数 > 1          THEN '姓名歧义(取在职优先)'
        WHEN p.id IS NOT NULL                           THEN '姓名命中'
        WHEN t.姓名数 = 1                               THEN '仅小票编码'
        ELSE                                                 '主档未收录'
    END                                   AS 关联方式,
    p.业务键                              AS 顾问业务键,
    p.所在部门                            AS 所在部门,
    p.归属市场                            AS 顾问归属市场,
    p.岗位角色                            AS 岗位角色,
    p.在职状态                            AS 在职状态,
    p.入职时间                            AS 入职时间,
    p.离职时间                            AS 离职时间,
    p.门店编码                            AS 门店编码,
    p.是否多部门                          AS 是否多部门,
    p.是否信息完整                        AS 是否信息完整,
    p.是否健康顾问                        AS 是否健康顾问,
    p.来源表                              AS 数据来源表,
    /* 一人多号 → 汇总成一列，避免 JOIN 放大行数 */
    (SELECT GROUP_CONCAT(ph.手机号 ORDER BY ph.id SEPARATOR ',')
       FROM dim_person_phone ph
      WHERE ph.人员ID = p.id)             AS 顾问手机号,

    /* ---------------- 三、订单与客户 ---------------- */
    o.订单创建时间                        AS 订单创建时间,
    o.买家姓名                            AS 买家姓名,
    o.买家手机号                          AS 买家手机号,
    o.商品名称                            AS 商品名称,
    o.商品数量                            AS 商品数量,
    o.订单成交金额                        AS 订单成交金额,
    o.订单抵用积分数                      AS 订单抵用积分数,
    o.订单状态                            AS 订单状态

FROM ads_onekey_relation_result o

/* ① 人员主档：按姓名去重成「一人一行」，重名时优先 在职 > 信息完整 > 健康顾问 > id 小 */
LEFT JOIN (
    SELECT * FROM (
        SELECT d.*,
               ROW_NUMBER() OVER (
                   PARTITION BY d.员工姓名
                   ORDER BY (d.在职状态 = '在职') DESC,
                            d.是否信息完整  DESC,
                            d.是否健康顾问  DESC,
                            d.id ASC
               ) AS rn
        FROM dim_person d
        WHERE d.员工姓名 <> ''
    ) x WHERE x.rn = 1
) p ON p.员工姓名 = o.健康顾问

/* ② 小票侧顾问编码：编码兜底 + 标记姓名歧义 */
LEFT JOIN (
    SELECT 健康顾问 AS 名,
           COUNT(DISTINCT 健康顾问编码) AS 姓名数,
           MIN(健康顾问编码)            AS 顾问编码
    FROM dim_ticket
    WHERE 健康顾问 <> '' AND 健康顾问编码 <> ''
    GROUP BY 健康顾问
) t ON t.名 = o.健康顾问

ORDER BY o.订单创建时间 DESC, o.订单号;
