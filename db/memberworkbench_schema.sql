-- ============================================================
-- memberworkbench 权威数仓建表脚本（幂等，安全可重复执行）
-- 所有语句均使用 IF NOT EXISTS，不会破坏已有数据。
--
-- 【建表真相源说明】dim_person / dim_person_phone / dim_person_conflict 三张表
-- 在人员治理时由 scripts/govern_person.py:673-722 用自己的 DDL 执行
-- RENAME→CREATE 重建。本文件中这三张表的定义必须与 govern_person.py 保持一致
-- （列类型、索引名皆然），否则空库 init 出来的结构与治理后不一致。
-- 修改这三张表时请同步改两处。其余表以本文件为唯一建表源。
-- ods_qw_contact / ads_qw_contact 的业务列由 services/qwkh.py::init_tables
-- 按 configs/ 配置动态维护，本文件只定义骨架/默认列，详见对应注释。
-- ============================================================

CREATE DATABASE IF NOT EXISTS `memberworkbench`
  DEFAULT CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE `memberworkbench`;

-- 1. 人员主档
-- ⚠️ 与 scripts/govern_person.py:673-696 的 DDL 保持一致（治理时会重建本表）
CREATE TABLE IF NOT EXISTS `dim_person` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `业务键` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '稳定锚点：姓名+号码+入职+来源哈希',
  `员工姓名` VARCHAR(64) NOT NULL DEFAULT '',
  `人员编号` VARCHAR(32) NOT NULL DEFAULT '',
  `所在部门` VARCHAR(128) NOT NULL DEFAULT '',
  `归属市场` VARCHAR(64) NOT NULL DEFAULT '',
  `岗位角色` VARCHAR(128) NOT NULL DEFAULT '',
  `在职状态` VARCHAR(16) NOT NULL DEFAULT '',
  `入职时间` DATE NULL,
  `离职时间` DATE NULL,
  `门店编码` VARCHAR(32) NOT NULL DEFAULT '',
  `岗位编码` VARCHAR(32) NOT NULL DEFAULT '',
  `是否多部门` VARCHAR(16) NOT NULL DEFAULT '',
  `是否信息完整` VARCHAR(16) NOT NULL DEFAULT '',
  `是否健康顾问` TINYINT NOT NULL DEFAULT 0,
  `来源表` VARCHAR(128) NOT NULL DEFAULT '',
  `首次入库` TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  `最后更新` TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_bizkey` (`业务键`),
  KEY `idx_name` (`员工姓名`),
  KEY `idx_market` (`归属市场`),
  KEY `idx_status` (`在职状态`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='人员主档（花名册治理后）';

-- 2. 人员手机号别名表
-- ⚠️ 与 scripts/govern_person.py:697-708 的 DDL 保持一致
CREATE TABLE IF NOT EXISTS `dim_person_phone` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `人员ID` BIGINT NOT NULL,
  `手机号` VARCHAR(32) NOT NULL,
  `生效起` DATE NULL,
  `生效止` DATE NULL,
  `created_at` TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_phone` (`手机号`),
  KEY `idx_pid` (`人员ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='人员手机号（一人多号）';

-- 3. 人员冲突表
-- ⚠️ 与 scripts/govern_person.py:709-722 的 DDL 保持一致
CREATE TABLE IF NOT EXISTS `dim_person_conflict` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `涉及人员ID` BIGINT NOT NULL DEFAULT 0,
  `涉及手机号` VARCHAR(32) NOT NULL DEFAULT '',
  `冲突类型` VARCHAR(32) NOT NULL DEFAULT '',
  `冲突详情` VARCHAR(1024) NOT NULL DEFAULT '',
  `待裁决` TINYINT NOT NULL DEFAULT 1,
  `裁决结果` VARCHAR(128) NOT NULL DEFAULT '',
  `裁决人` VARCHAR(64) NOT NULL DEFAULT '',
  `created_at` TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_type` (`冲突类型`),
  KEY `idx_pid` (`涉及人员ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='人员冲突待裁决';

-- 4. 用户判断记忆表（永不重建）
CREATE TABLE IF NOT EXISTS `cfg_person_decision` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `规则类型` VARCHAR(64) NOT NULL DEFAULT '',
  `识别姓名` VARCHAR(100) NULL,
  `识别手机号` VARCHAR(32) NULL,
  `关联姓名` VARCHAR(100) NULL,
  `关联手机号` VARCHAR(32) NULL,
  `目标值` VARCHAR(255) NULL,
  `冲突类型` VARCHAR(64) NULL,
  `置信度` VARCHAR(32) NULL,
  `原话` TEXT NULL,
  `来源` VARCHAR(128) NULL,
  `生效起` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_decision_type` (`规则类型`),
  KEY `idx_decision_name` (`识别姓名`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 5. 人员修复留痕表
CREATE TABLE IF NOT EXISTS `log_person_fix` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `人员ID` BIGINT NULL,
  `员工姓名` VARCHAR(100) NULL,
  `识别手机号` VARCHAR(32) NULL,
  `字段名` VARCHAR(64) NULL,
  `原值` VARCHAR(255) NULL,
  `新值` VARCHAR(255) NULL,
  `原因` VARCHAR(255) NULL,
  `操作人` VARCHAR(64) NULL,
  `来源` VARCHAR(128) NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_fix_person` (`人员ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 6. 商品分类字典底表
CREATE TABLE IF NOT EXISTS `dim_goods_dict` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `商品名称` VARCHAR(255) NOT NULL DEFAULT '',
  `一级分类` VARCHAR(100) NULL,
  `二级分类` VARCHAR(100) NULL,
  `商品规格` VARCHAR(128) NULL,
  `售卖渠道` VARCHAR(100) NULL,
  `规格` VARCHAR(128) NULL,
  `包装数量` VARCHAR(64) NULL,
  `每日服用数量` VARCHAR(64) NULL,
  `服用方法` VARCHAR(128) NULL,
  `理论服用天数` VARCHAR(64) NULL,
  `产品类别` VARCHAR(100) NULL,
  `单位` VARCHAR(32) NULL,
  `是否套组` VARCHAR(32) NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_goods_name` (`商品名称`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 7. 线下会员小票底表
CREATE TABLE IF NOT EXISTS `dim_ticket` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `提单时间` VARCHAR(32) NULL,
  `年` INT NULL,
  `月` INT NULL,
  `所属月` VARCHAR(16) NULL,
  `提单编号` VARCHAR(128) NULL,
  `渠道` VARCHAR(64) NULL,
  `市场` VARCHAR(100) NULL,
  `门店编码` VARCHAR(100) NULL,
  `门店名称` VARCHAR(200) NULL,
  `健康顾问编码` VARCHAR(100) NULL,
  `健康顾问` VARCHAR(100) NULL,
  `岗位` VARCHAR(100) NULL,
  `消费者手机号` VARCHAR(32) NULL,
  `积分` DECIMAL(14,2) NULL,
  `小票金额` DECIMAL(14,2) NULL,
  `佣金` DECIMAL(14,2) NULL,
  `商品名称` VARCHAR(255) NULL,
  `商品编码` VARCHAR(100) NULL,
  `数量` DECIMAL(14,2) NULL,
  `规格` VARCHAR(128) NULL,
  `单位` VARCHAR(32) NULL,
  `状态` VARCHAR(64) NULL,
  `归属市场` VARCHAR(100) NULL,
  `会员来源` VARCHAR(100) NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_ticket_phone` (`消费者手机号`),
  KEY `idx_ticket_time` (`提单时间`),
  KEY `idx_ticket_consultant` (`健康顾问`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 8. 有赞订单原始层
CREATE TABLE IF NOT EXISTS `ods_youzan_order` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `订单号` VARCHAR(128) NOT NULL DEFAULT '',
  `商品名称` VARCHAR(255) NULL,
  `订单状态` VARCHAR(64) NULL,
  `订单类型` VARCHAR(64) NULL,
  `订单创建时间` VARCHAR(32) NULL,
  `买家付款时间` VARCHAR(32) NULL,
  `交易成功时间` VARCHAR(32) NULL,
  `订单商品总件数` INT NULL,
  `收货人提货人` VARCHAR(100) NULL,
  `收货人手机号` VARCHAR(32) NULL,
  `收货人省份` VARCHAR(64) NULL,
  `收货人城市` VARCHAR(64) NULL,
  `收货人地区` VARCHAR(64) NULL,
  `详细收货地址` VARCHAR(512) NULL,
  `买家姓名` VARCHAR(100) NULL,
  `买家手机号` VARCHAR(32) NULL,
  `应收订单金额` DECIMAL(14,2) NULL,
  `订单实付金额` DECIMAL(14,2) NULL,
  `订单抵用积分数` DECIMAL(14,2) NULL,
  `买家昵称` VARCHAR(128) NULL,
  `商品数量` INT NULL,
  `商品单价` DECIMAL(14,2) NULL,
  `商品退款状态` VARCHAR(64) NULL,
  `商品已退款金额` DECIMAL(14,2) NULL,
  `买家是否会员` VARCHAR(32) NULL,
  `商品实际成交金额` DECIMAL(14,2) NULL,
  `导入批次` VARCHAR(64) NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_ods_order_no` (`订单号`),
  KEY `idx_ods_created` (`订单创建时间`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 9. 清洗后订单明细层
CREATE TABLE IF NOT EXISTS `dwd_order_cleaned` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `订单号` VARCHAR(128) NOT NULL DEFAULT '',
  `商品名称` VARCHAR(255) NULL,
  `订单状态` VARCHAR(64) NULL,
  `订单创建时间` VARCHAR(32) NULL,
  `买家姓名` VARCHAR(100) NULL,
  `买家手机号` VARCHAR(32) NULL,
  `收货人提货人` VARCHAR(100) NULL,
  `收货人手机号` VARCHAR(32) NULL,
  `订单抵用积分数` DECIMAL(14,2) NULL,
  `商品实际成交金额` DECIMAL(14,2) NULL,
  `一级分类` VARCHAR(100) NULL,
  `手机号是否脏` TINYINT NOT NULL DEFAULT 0,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_dwd_order_no` (`订单号`),
  KEY `idx_dwd_created` (`订单创建时间`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 10. 订单匹配结果层
CREATE TABLE IF NOT EXISTS `dws_order_matched` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `订单号` VARCHAR(128) NOT NULL,
  `健康顾问` VARCHAR(100) NULL,
  `归属市场` VARCHAR(100) NULL,
  `购买属性` VARCHAR(32) NULL,
  `健康值` INT NOT NULL DEFAULT 0,
  `健康值原因` VARCHAR(255) NULL,
  `是否人工干预` TINYINT NOT NULL DEFAULT 0,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_dws_order_no` (`订单号`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 11. 应用产出结果表
CREATE TABLE IF NOT EXISTS `ads_analysis_result` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `任务ID` VARCHAR(64) NOT NULL DEFAULT '',
  `批次号` VARCHAR(64) NOT NULL DEFAULT '',
  `时间区间` VARCHAR(64) NULL,
  `健康值` INT NOT NULL DEFAULT 0,
  `健康值原因` VARCHAR(255) NULL,
  `是否人工干预` TINYINT NOT NULL DEFAULT 0,
  `订单号` VARCHAR(128) NOT NULL,
  `健康顾问` VARCHAR(100) NULL,
  `归属市场` VARCHAR(100) NULL,
  `购买属性` VARCHAR(32) NULL,
  `买家姓名` VARCHAR(100) NULL,
  `人员编码` VARCHAR(64) NULL,
  `买家手机号` VARCHAR(32) NULL,
  `商品数量` INT NULL,
  `订单创建时间` VARCHAR(32) NULL,
  `订单成交金额` DECIMAL(14,2) NULL,
  `商品名称` VARCHAR(255) NULL,
  `订单抵用积分数` DECIMAL(14,2) NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_ads_order_no` (`订单号`),
  KEY `idx_ads_task_batch` (`任务ID`, `批次号`),
  KEY `idx_ads_phone` (`买家手机号`),
  KEY `idx_ads_hp` (`健康值`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 12. 分析任务清单表
CREATE TABLE IF NOT EXISTS `analysis` (
  `id` INT NOT NULL AUTO_INCREMENT,
  `任务键` VARCHAR(64) NOT NULL,
  `名称` VARCHAR(128) NOT NULL,
  `是否启用` TINYINT NOT NULL DEFAULT 1,
  `最后运行时间` DATETIME NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_task_key` (`任务键`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 13. 分析批次进度表
CREATE TABLE IF NOT EXISTS `analysis_batch` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `批次号` VARCHAR(64) NOT NULL,
  `任务ID` VARCHAR(64) NOT NULL,
  `时间区间` VARCHAR(64) NULL,
  `开始时间` DATETIME NULL,
  `结束时间` DATETIME NULL,
  `耗时秒` INT DEFAULT 0,
  `状态` VARCHAR(32) NOT NULL DEFAULT '运行中',
  `当前步骤` VARCHAR(64) NULL,
  `进度` INT NOT NULL DEFAULT 0,
  `订单总数` INT DEFAULT 0,
  `自购` INT DEFAULT 0,
  `顾客` INT DEFAULT 0,
  `异常数` INT DEFAULT 0,
  `无法归属` INT DEFAULT 0,
  `商品未识别` INT DEFAULT 0,
  `规则快照` TEXT NULL,
  `错误信息` TEXT NULL,
  `触发人` VARCHAR(64) NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_batch_no` (`批次号`),
  KEY `idx_batch_task` (`任务ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 14. 分析运行历史日志表
CREATE TABLE IF NOT EXISTS `analysis_run_log` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `任务ID` VARCHAR(64) NOT NULL,
  `批次号` VARCHAR(64) NULL,
  `时间区间` VARCHAR(64) NULL,
  `开始时间` DATETIME NULL,
  `结束时间` DATETIME NULL,
  `耗时秒` INT DEFAULT 0,
  `订单总数` INT DEFAULT 0,
  `自购` INT DEFAULT 0,
  `顾客` INT DEFAULT 0,
  `异常` INT DEFAULT 0,
  `无法归属` INT DEFAULT 0,
  `商品未识别` INT DEFAULT 0,
  `状态` VARCHAR(32) NOT NULL DEFAULT '成功',
  `当前步骤` VARCHAR(64) NULL,
  `进度` INT DEFAULT 100,
  `错误信息` TEXT NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_runlog_task` (`任务ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 15. 数据源同步日志表
CREATE TABLE IF NOT EXISTS `log_sync` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `维度类型` VARCHAR(64) NOT NULL DEFAULT '',
  `文件名` VARCHAR(255) NULL,
  `文件修改时间` DATETIME NULL,
  `行数` INT DEFAULT 0,
  `状态` VARCHAR(32) NOT NULL DEFAULT '成功',
  `错误信息` TEXT NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_sync_dim` (`维度类型`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 16. 人工干预留痕表
CREATE TABLE IF NOT EXISTS `log_manual_override` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `订单号` VARCHAR(128) NOT NULL,
  `原顾问` VARCHAR(100) NULL,
  `改前市场` VARCHAR(100) NULL,
  `改前购买属性` VARCHAR(32) NULL,
  `新顾问` VARCHAR(100) NOT NULL,
  `操作人` VARCHAR(64) NULL,
  `created_at` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_override_order` (`订单号`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 17. 花名册变更批次表
CREATE TABLE IF NOT EXISTS `log_roster_batch` (
  `批次ID` BIGINT NOT NULL AUTO_INCREMENT,
  `触发来源` VARCHAR(32) NOT NULL DEFAULT '',
  `开始时间` DATETIME NULL,
  `结束时间` DATETIME NULL,
  `状态` VARCHAR(16) NOT NULL DEFAULT '成功',
  `处理总数` INT NOT NULL DEFAULT 0,
  `成功数` INT NOT NULL DEFAULT 0,
  `失败数` INT NOT NULL DEFAULT 0,
  `摘要` VARCHAR(255) NULL,
  `来源凭证` VARCHAR(512) NULL,
  PRIMARY KEY (`批次ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 18. 花名册变更字段明细表
CREATE TABLE IF NOT EXISTS `log_roster_change` (
  `变更ID` BIGINT NOT NULL AUTO_INCREMENT,
  `批次ID` BIGINT NULL,
  `人员ID` BIGINT NULL,
  `员工姓名` VARCHAR(64) NULL,
  `识别手机号` VARCHAR(32) NULL,
  `字段名` VARCHAR(32) NULL,
  `原值` VARCHAR(255) NULL,
  `新值` VARCHAR(255) NULL,
  `变更类型` VARCHAR(16) NULL,
  `结果` VARCHAR(16) NOT NULL DEFAULT '成功',
  `失败原因` VARCHAR(512) NULL,
  `操作人` VARCHAR(64) NULL,
  `触发来源` VARCHAR(32) NULL,
  `来源凭证` VARCHAR(512) NULL,
  `图像引擎` VARCHAR(32) NULL COMMENT '识别图片用的引擎：RapidOCR / Qwen3-VL（空=非图片录入或历史数据）',
  `时间` DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`变更ID`),
  KEY `idx_rc_batch` (`批次ID`),
  KEY `idx_rc_name` (`员工姓名`),
  KEY `idx_rc_phone` (`识别手机号`),
  KEY `idx_rc_time` (`时间`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 19. 花名册变动前快照表
CREATE TABLE IF NOT EXISTS `roster_snapshot` (
  `快照ID` BIGINT NOT NULL AUTO_INCREMENT,
  `快照时间` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `触发来源` VARCHAR(64) NULL,
  `行数` INT NOT NULL DEFAULT 0,
  `数据JSON` LONGTEXT NULL,
  PRIMARY KEY (`快照ID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 20. 企微客户添加清洗明细表
CREATE TABLE IF NOT EXISTS `dwd_qw_contact` (
  `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
  `批次号` VARCHAR(64) NOT NULL,
  `客户名称` VARCHAR(255) NULL,
  `添加人` VARCHAR(128) NULL,
  `添加人账号` VARCHAR(128) NULL,
  `添加人所属部门` TEXT NULL,
  `添加时间` VARCHAR(64) NULL,
  `来源` VARCHAR(128) NULL,
  `模糊市场` VARCHAR(128) NULL,
  `归属市场` VARCHAR(128) NULL,
  `门店编码` VARCHAR(64) NULL,
  `门店名称` VARCHAR(255) NULL,
  `匹配状态` VARCHAR(32) NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX `idx_qw_dwd_batch` (`批次号`),
  INDEX `idx_qw_dwd_market` (`归属市场`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 21. 企微客户添加批次日志表
CREATE TABLE IF NOT EXISTS `log_qw_batch` (
  `id` BIGINT AUTO_INCREMENT PRIMARY KEY,
  `批次号` VARCHAR(64) NOT NULL UNIQUE,
  `指纹` VARCHAR(32) NOT NULL,
  `文件名` VARCHAR(255) NOT NULL,
  `文件修改时间` DATETIME NULL,
  `原始行数` INT NOT NULL DEFAULT 0,
  `匹配成功数` INT NOT NULL DEFAULT 0,
  `未找到数` INT NOT NULL DEFAULT 0,
  `状态` VARCHAR(16) NOT NULL DEFAULT '运行中',
  `错误信息` TEXT NULL,
  `开始时间` DATETIME NULL,
  `结束时间` DATETIME NULL,
  `耗时秒` INT NOT NULL DEFAULT 0,
  `触发人` VARCHAR(64) NULL,
  INDEX `idx_qw_log_fp` (`指纹`),
  INDEX `idx_qw_log_start` (`开始时间`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 22. 企微客户添加原始层（ODS）
-- 业务列（客户名称/手机/标签组1..36 等）由 services/qwkh.py::init_tables 按
-- configs/企微客户添加.json 的 RAW_COLUMNS 动态建列/补列；此处只定义骨架。
CREATE TABLE IF NOT EXISTS `ods_qw_contact` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `批次号` VARCHAR(64) NOT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  INDEX `idx_qw_ods_batch` (`批次号`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='企微客户添加原始层（业务列由 qwkh.py 动态维护）';

-- 23. 企微客户添加结果层（ADS）
-- 业务列由 services/qwkh.py::init_tables 按 keep_columns 动态建列/补列；此处只定义骨架。
CREATE TABLE IF NOT EXISTS `ads_qw_contact` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `批次号` VARCHAR(64) NOT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  INDEX `idx_qw_ads_batch` (`批次号`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='企微客户添加结果层（业务列由 qwkh.py 动态维护）';

-- 24. 一键关系结果表（ADS）—— 与真实库 SHOW CREATE TABLE 一致。
-- 唯一键 uk_order_goods(订单号,商品名称) 使 INSERT_SQL 的 ON DUPLICATE KEY UPDATE 生效。
CREATE TABLE IF NOT EXISTS `ads_onekey_relation_result` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `任务ID` VARCHAR(32) NOT NULL DEFAULT 'okrel' COMMENT '固定 okrel',
  `批次号` VARCHAR(32) NOT NULL DEFAULT '',
  `时间区间` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '一键关系为全量，写「全部」',
  `健康值` INT NOT NULL DEFAULT '0' COMMENT '0-100',
  `健康值原因` VARCHAR(1024) NOT NULL DEFAULT '',
  `是否人工干预` TINYINT NOT NULL DEFAULT '0',
  `订单号` VARCHAR(64) NOT NULL DEFAULT '',
  `健康顾问` VARCHAR(64) NOT NULL DEFAULT '',
  `归属市场` VARCHAR(64) NOT NULL DEFAULT '',
  `购买属性` VARCHAR(16) NOT NULL DEFAULT '' COMMENT '自购/顾客',
  `买家姓名` VARCHAR(64) NOT NULL DEFAULT '',
  `人员编码` VARCHAR(64) NOT NULL DEFAULT '',
  `买家手机号` VARCHAR(16) NOT NULL DEFAULT '',
  `商品数量` VARCHAR(32) NOT NULL DEFAULT '',
  `订单创建时间` DATETIME DEFAULT NULL,
  `订单成交金额` DECIMAL(12,2) NOT NULL DEFAULT '0.00',
  `商品名称` VARCHAR(128) NOT NULL DEFAULT '',
  `订单抵用积分数` BIGINT NOT NULL DEFAULT '0',
  `渠道` VARCHAR(64) NOT NULL DEFAULT '',
  `订单状态` VARCHAR(32) NOT NULL DEFAULT '' COMMENT '一键关系不过滤，故留存状态',
  `来源手机号` VARCHAR(16) NOT NULL DEFAULT '' COMMENT '命中匹配的那个号（买家或收货人）',
  `匹配层` VARCHAR(16) NOT NULL DEFAULT '' COMMENT 'ads/花名册/小票，便于追溯',
  `created_at` TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_order_goods` (`订单号`, `商品名称`),
  KEY `idx_batch` (`批次号`),
  KEY `idx_phone` (`买家手机号`),
  KEY `idx_consultant` (`健康顾问`),
  KEY `idx_health` (`健康值`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='ADS: 一键关系专用结果表（读 ods 全量订单，不过滤不清洗）';
