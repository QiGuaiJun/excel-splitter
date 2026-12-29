# -*- coding: utf-8 -*-
"""OCR 回退路径测试：把 rapidocr 的文字行解析成人员记录。
纯函数测试，不依赖 OCR 引擎本身（engine 结果由测试提供）。
"""
import pytest
from services.quick_ocr import (
    group_ocr_lines, parse_group, ocr_lines_to_records, lines_to_pairs,
)

OA_LINES = [
    "健康顾问离职流程", "流程编号", "jkgwlz2026120312200", "发起人", "袁芬芬",
    "申请时间", "2026-12-03 11:27", "所在市场", "宁波OTC部", "门店类型", "其他门店",
    "补岗说明", "离职补岗时间", "促销员编号", "P0009917", "离职促销名称", "杨群飞",
    "身份证号", "330225197507235842", "手机号码", "13566504806", "促销员类型", "专职",
    "终端编号", "T0003001", "终端名称", "三江购物俱乐部股份有限公司象山西周分公司",
    "离职时间", "2026-11-20", "交接人编号", "交接促销名称",
]


def test_lines_to_pairs_split_format():
    """OA表单：标签一行、值一行。"""
    pairs = lines_to_pairs(OA_LINES)
    assert pairs.get("姓名") == "杨群飞"
    assert pairs.get("手机号") == "13566504806"
    assert pairs.get("市场") == "宁波OTC部"
    assert pairs.get("岗位") == "专职"
    assert pairs.get("离职时间") == "2026-11-20"
    # 发起人不是本人，不能当姓名
    assert pairs.get("姓名") != "袁芬芬"


def test_oa_form_to_records():
    """真实OA离职流程 → 解析出1条记录。"""
    recs = ocr_lines_to_records(OA_LINES)
    assert len(recs) == 1
    r = recs[0]
    assert r["姓名"] == "杨群飞"
    assert r["手机号"] == "13566504806"
    assert r["市场"] == "宁波OTC部"
    assert r["岗位"] == "专职"
    assert r["missing"] == []

LINES = [
    "人员变更通知（钉钉）",
    "姓名：张三",
    "手机号：13800138000",
    "部门：上海市场",
    "岗位：兼职",
    "姓名：李四",
    "手机号：13912345678",
    "部门：杭州市场",
    "岗位：专职",
]


def test_group_ocr_lines():
    groups = group_ocr_lines(LINES)
    assert len(groups) == 2
    assert any("姓名：张三" in g for g in groups)
    assert any("姓名：李四" in g for g in groups)


def test_parse_group_fields():
    group = ["姓名：张三", "手机号：13800138000", "部门：上海市场", "岗位：兼职"]
    rec = parse_group(group)
    assert rec["姓名"] == "张三"
    assert rec["手机号"] == "13800138000"
    assert rec["部门"] == "上海市场"
    assert rec["岗位"] == "兼职"


def test_ocr_lines_to_records_full():
    recs = ocr_lines_to_records(LINES)
    assert len(recs) == 2
    assert recs[0]["姓名"] == "张三" and recs[1]["姓名"] == "李四"


def test_ocr_lines_to_records_missing_phone():
    lines = ["姓名：王五", "部门：北京市场"]
    recs = ocr_lines_to_records(lines)
    assert len(recs) == 1
    assert "手机号" in recs[0]["missing"]


# 用户 12-07 上传的「员工档案」截图：部门跨多行长路径、职位标签、+86 手机号
EMP_LINES = [
    "企业/组织", "森宇控股集团有限公司", "姓名", "黄馨漪",
    "部门", "浙江森山生物科技有限公司-事业", "中心-综合管培生部",
    "职位", "综合管培生", "手机号", "+86-17774071577", "员工档案", "查看详情",
]


def test_employee_archive_multiline_dept_and_country_code():
    recs = ocr_lines_to_records(EMP_LINES)
    assert len(recs) == 1
    r = recs[0]
    assert r["姓名"] == "黄馨漪"
    assert r["部门"] == "综合管培生部"      # 长路径取最后一段
    assert r["岗位"] == "综合管培生"        # 职位 → 岗位
    assert r["手机号"] == "17774071577"     # 去 +86-
    assert r["missing"] == []


def test_oa_form_not_poisoned_by_multiline():
    """OA 截图不能被多行累积误伤：终端编号等无分隔符说明不得并入岗位。"""
    recs = ocr_lines_to_records(OA_LINES)
    r = recs[0]
    assert r["岗位"] == "专职"
    assert r["姓名"] == "杨群飞"


# 用户 12-07 上传的「健康顾问入职确认流程」截图（第三种格式）：
# 标签叫 促销员姓名/促销员手机号/上岗日期；市场无独立标签；申请人不是本人。
ENTRY_LINES = [
    "健康顾问入职确认流程", "流程编号", "JKGWRZ2026120714245", "申请人", "蒋明芳",
    "发起时间", "2026-12-07", "杭州郊县商务商超", "门店类型", "终端编码", "T0004642",
    "终端名称", "杭州联华华商集团有限公司桐庐分水店", "促销员类型", "专职",
    "促销员姓名", "胡利红", "促销员手机号", "13588134138", "身份证号", "330122197303313525",
    "上岗日期", "2026-12-08", "原工作品牌", "服装", "是否进行工具指导", "是否进行资料交接",
]


def test_entry_confirmation_format():
    recs = ocr_lines_to_records(ENTRY_LINES)
    assert len(recs) == 1
    r = recs[0]
    assert r["姓名"] == "胡利红"          # 促销员姓名，不是申请人蒋明芳
    assert r["手机号"] == "13588134138"  # 促销员手机号
    assert r["岗位"] == "专职"            # 促销员类型
    assert r["市场"] == "杭州郊县商务商超"  # 无标签，从无标签行兜底
    assert r["在职状态"] == "在职"         # 入职流程 → 在职
    assert r["missing"] == []


def test_entry_excludes_applicant():
    """申请人（办手续的人）绝不能当成本人。"""
    r = ocr_lines_to_records(ENTRY_LINES)[0]
    assert r["姓名"] != "蒋明芳"


# 2026-12-22 郑吉儿真实截图：入职流程无独立市场标签，市场站点「宁波商务部」，
# 而终端名称「浙江家家福超市有限公司余姚富巷店」含「超市」，曾被误当市场。
ZHENG_LINES = [
    "健康顾问入职确认流程", "流程编号", "JKGWRZ2026121414252", "申请人", "郭建发",
    "发起时间", "2026-12-14", "宁波商务部", "门店类型", "常规无折扣签署协议门店?",
    "终端编码", "T0000620", "终端名称", "浙江家家福超市有限公司余姚富巷店",
    "促销员类型", "专职", "促销员姓名", "郑吉儿", "促销员手机号", "13958383277",
    "身份证号", "330219197705110461", "上岗日期", "2026-12-15",
    "原工作品牌", "汽车销售", "是否进行工具指导", "是否进行资料交接",
]


def test_terminal_name_never_becomes_market():
    """终端名称（门店/公司名）不是市场；市场取页面里的市场站点名。"""
    r = ocr_lines_to_records(ZHENG_LINES)[0]
    assert r["姓名"] == "郑吉儿"
    assert r["市场"] == "宁波商务部", "实际=%r" % r["市场"]
    assert r["门店编码"] == "T0000620"
    assert r["岗位"] == "专职"


# 用户 12-08：真实截图「离职促销名称」栏为空，OCR 把下一行标签「身份证号」当成了姓名。
# 修复后：姓名必须为空（missing 含姓名），绝不能是任一表单标签或身份证号。
EMPTY_NAME_LINES = [
    "健康顾问离职流程", "流程编号", "jkgwlz2026120712204", "发起人", "罗丽华",
    "申请时间", "2026-12-07 13:58", "所在市场", "上海营销部", "门店类型", "其他门店",
    "补岗说明", "中秋临促离职", "离职补岗时间", "促销员编号", "P0015397",
    "离职促销名称", "身份证号", "412722198105176522", "手机号码", "15026923056",
    "促销员类型", "临时促销", "终端编号", "T0007252", "终端名称", "上海世纪联华外高桥购物有限公司",
    "离职时间", "2026-10-31", "交接人编号", "交接促销名称", "附件",
]


def test_empty_name_not_filled_with_next_label():
    """姓名栏为空时，绝不能把下一个标签「身份证号」当成姓名。"""
    r = ocr_lines_to_records(EMPTY_NAME_LINES)[0]
    assert r["姓名"] == "", "姓名应为空，实际=%r" % r["姓名"]
    assert "姓名" in r["missing"], "缺姓名应被标出，交由人工补全"
    # 其他字段仍应正常解析
    assert r["手机号"] == "15026923056"
    assert r["市场"] == "上海营销部"
    assert r["岗位"] == "临时促销"


def test_form_labels_never_become_name():
    """任意表单标签出现在姓名字段值位置都应被拒绝（OA_LABELS 的 known 集或 _FORM_LABELS 二者之一）。"""
    from services.quick_ocr import _FORM_LABELS, OA_LABELS
    guarded = set(_FORM_LABELS) | set(OA_LABELS.keys())
    for label in ["身份证号", "身份证住址", "学历", "手机号码", "促销员编号", "终端名称"]:
        assert label in guarded, "%s 未被任何标签集保护" % label


def test_invalid_phone_value_not_accepted():
    """手机号栏读到非手机号内容（如 OCR 误读成「自」）→ 字段保持空，交补读/人工。

    真实故障：12-16 嵇彦离职截图，手机号码栏 OCR 读成「自」，伴生出来的
    「识别手机号=自」写进审计，然后因 missing 手机号一直失败。
    """
    lines = ["离职促销名称", "嵇彦", "手机号码", "自", "促销员类型", "专职"]
    pairs = lines_to_pairs(lines)
    assert pairs.get("手机号", "") == ""
    r = ocr_lines_to_records(lines)[0]
    assert r["姓名"] == "嵇彦"
    assert r["手机号"] == ""
    assert "手机号" in r["missing"]


def test_phone_with_garbage_lines_before_real_number():
    """钉钉员工档案页：手机号标签后夹「自」「4」误读行，真号码在后面（+86-...）。

    真实故障：12-18 嵇彦档案截图，OCR 读出
    「手机号 / 自 / 4 / +86-13335915901 / ☆」，真号码在窗口第 3 行。
    """
    lines = ["姓名", "嵇彦", "部门", "浙江森山生物科技有限公司-事业中心-综合管培生部",
             "嵇彦", "职位", "综合管培生", "手机号", "自", "4", "+86-13335915901",
             "☆", "员工档案"]
    pairs = lines_to_pairs(lines)
    assert pairs.get("手机号") == "13335915901"
    assert pairs.get("部门") == "浙江森山生物科技有限公司-事业中心-综合管培生部"
    assert pairs.get("岗位") == "综合管培生"
    r = ocr_lines_to_records(lines)[0]
    assert r["姓名"] == "嵇彦"
    assert r["手机号"] == "13335915901"
    assert "手机号" not in r["missing"]


def test_phone_plus86_and_separators():
    from services.quick_ocr import _normalize_phone
    assert _normalize_phone("+86-13335915901") == "13335915901"
    assert _normalize_phone("86 133 3591 5901") == "13335915901"
    assert _normalize_phone("13335915901") == "13335915901"
    assert _normalize_phone("自") == ""
    assert _normalize_phone("") == ""


# ---- 值单元格定点补读（2026-12-12 用户上传的「刘伟」入职截图）----
# 现象：整图 OCR 读出了 44 行，标签「促销员姓名」读到了，但值「刘伟」整行漏检
# （检测头对单独一个短名字的文本框不敏感，放大 2x/3x 仍漏），
# 结果 missing 含姓名 → 自动录入报「必填字段缺失：姓名」并卡在已录入目录。
# 修法：标签读到了但值为空时，把标签右侧单元格裁出来放大后单独识别。

def _fake_boxes(n):
    """造 n 个标签框：同一列、逐行向下。"""
    return [[[560, 20 + i * 30], [620, 20 + i * 30], [620, 40 + i * 30], [560, 40 + i * 30]]
            for i in range(n)]


def test_value_ok_rejects_labels_and_ids():
    from services.quick_ocr import _value_ok
    assert _value_ok("姓名", "刘伟")
    assert not _value_ok("姓名", "身份证号")      # 下一个标签
    assert not _value_ok("姓名", "230606197501302425")  # 身份证号当姓名
    assert not _value_ok("姓名", "促销员手机号")
    assert not _value_ok("姓名", "")              # 空格子
    assert not _value_ok("手机号", "T0000179")     # 非手机号
    assert _value_ok("手机号", "18845998582")


def test_recover_reads_right_cell_when_value_missing(tmp_path):
    """标签有、值整行漏检 → 从右侧单元格补回姓名，missing 清空。"""
    from PIL import Image
    from services.quick_ocr import _recover_missing_values
    img_path = str(tmp_path / "a.png")
    Image.new("RGB", (900, 300), "white").save(img_path)

    lines = ["健康顾问入职确认流程", "促销员类型", "专职", "促销员姓名",
             "促销员手机号", "18845998582", "上岗日期", "2026-12-01"]
    boxes = _fake_boxes(len(lines))
    recs = [__import__("services.quick_extract", fromlist=["x"]).normalize_record(
        {"姓名": "", "手机号": "18845998582", "岗位": "专职", "入职时间": "2026-12-01"})]
    assert "姓名" in recs[0]["missing"]

    class FakeEngine:
        """_recover 只会拿裁出来的值单元格来问，统一答「刘伟」。"""
        def __call__(self, im):
            return ([[None, "刘伟", 0.99]], None)

    _recover_missing_values(img_path, FakeEngine(), lines, boxes, recs)
    assert recs[0]["姓名"] == "刘伟"
    assert recs[0]["missing"] == []


def test_recover_keeps_blank_when_cell_empty(tmp_path):
    """姓名栏本身是空的（用户 12-08 场景）→ 补读不到就保持空，绝不编造。"""
    from PIL import Image
    from services.quick_ocr import _recover_missing_values
    img_path = str(tmp_path / "b.png")
    Image.new("RGB", (900, 300), "white").save(img_path)
    lines = ["离职流程", "离职促销名称", "身份证号", "手机号码", "15026923056"]
    boxes = _fake_boxes(len(lines))
    from services.quick_extract import normalize_record
    recs = [normalize_record({"姓名": "", "手机号": "15026923056"})]

    class FakeEngine:
        def __call__(self, im):
            return ([[None, "身份证号", 0.9]], None)   # 若裁到的是下一个标签

    _recover_missing_values(img_path, FakeEngine(), lines, boxes, recs)
    assert recs[0]["姓名"] == ""
    assert "姓名" in recs[0]["missing"]


TONGM_LINES = [
    "森宇控股集团有限公司", "企业/组织", "森宇控股集团有限公司", "美凤", "姓名", "童美凤",
    "部门", "商务商超领航部-湖州销售部-", "湖州销售部促销员组", "童美凤", "职位", "健康顾问",
    "手机号", "+86-13819291493", "更多信息", "昵称", "童美凤",
]


def test_employee_archive_market_path_resolves_to_standard_market():
    """2026-12-28 童美凤：OCR 读全了「商务商超领航部-湖州销售部-湖州销售部促销员组」，
    不能解析成「湖州销售部促销员组」（归属市场会变职能部门），应落到标准市场 湖州商务商超。"""
    recs = ocr_lines_to_records(TONGM_LINES)
    assert len(recs) == 1
    r = recs[0]
    assert r["姓名"] == "童美凤" and r["手机号"] == "13819291493"
    assert r["部门"] == "湖州商务商超"
    assert r["岗位"] == "健康顾问"


TONGM_LINES = [
    "森宇控股集团有限公司", "企业/组织", "森宇控股集团有限公司", "美凤", "姓名", "童美凤",
    "部门", "商务商超领航部-湖州销售部-", "湖州销售部促销员组", "童美凤", "职位", "健康顾问",
    "手机号", "+86-13819291493", "更多信息", "昵称", "童美凤",
]


DUAN_LINES = [
    "森宇控股集团有限公司", "企业/组织", "森宇控股集团有限公司", "增鑫",
    "姓名", "段增盘", "部门", "浙江森山生物科技有限公司-事", "业中心-综合管培生部",
    "段增鑫", "职位", "综合管培生", "手机号", "自", "+86-18153769265",
    "员工档案", "查看详情", "更多信息", "昵称", "段增盘", "发消息", "钉钉号", "j8v-rjrtlb3hu",
]


def test_name_ocr_typo_fixed_by_repeated_name_and_reference_department():
    """段增鑫截图：OCR 把姓名读成段增盘，但页面重复出现全名段增鑫且头像「增鑫」佐证；
    纠偏后姓名正确、部门不再把重复姓名拼进「综合管培生部段增鑫」。"""
    r = ocr_lines_to_records(DUAN_LINES)[0]
    assert r["姓名"] == "段增鑫"
    assert r["部门"] == "综合管培生部"
    assert r["手机号"] == "18153769265"


DUAN_LINES = [
    "森宇控股集团有限公司", "企业/组织", "森宇控股集团有限公司", "增鑫",
    "姓名", "段增盘", "部门", "浙江森山生物科技有限公司-事", "业中心-综合管培生部",
    "段增鑫", "职位", "综合管培生", "手机号", "自", "+86-18153769265",
    "员工档案", "查看详情", "更多信息", "昵称", "段增盘", "发消息", "钉钉号", "j8v-rjrtlb3hu",
]


HAN_LINES = [
    "森宇控股集团有限公司", "企业/组织", "森宇控股集团有限公司", "姓名", "韩慧仁",
    "部门", "浙江森山生物科技有限公司-事", "业中心-综合管培生部", "185******83",
    "职位", "综合管培生", "手机号", "+86-18544179183", "更多信息", "昵称", "185******83",
]


def test_department_does_not_swallow_masked_phone_from_avatar():
    """2026-12-29 韩慧仁：头像上的脱敏手机号 185******83 被拼进部门，应停掉只留综合管培生部。"""
    r = ocr_lines_to_records(HAN_LINES)[0]
    assert r["姓名"] == "韩慧仁"
    assert r["部门"] == "综合管培生部"
    assert r["手机号"] == "18544179183"


HAN_LINES = [
    "森宇控股集团有限公司", "企业/组织", "森宇控股集团有限公司", "姓名", "韩慧仁",
    "部门", "浙江森山生物科技有限公司-事", "业中心-综合管培生部", "185******83",
    "职位", "综合管培生", "手机号", "+86-18544179183", "更多信息", "昵称", "185******83",
]


def test_recheck_corrects_misread_market_via_crop_and_warns_when_truly_missing(tmp_path, monkeypatch):
    """市场不在映射表：先复读裁剪区域；能读出映射表里的市场就纠正，仍查不到才挂提醒。"""
    from PIL import Image
    from services import quick_ocr
    img = tmp_path / "shot.png"
    Image.new("RGB", (40, 20), "white").save(img)
    boxes = [[0, 0, 10, 10], [0, 0, 10, 10]]

    # 1) 复读纠正 OCR 错字：火星销售部 → 上海OTC部（映射表→上海市场）
    rec = {"姓名": "测试人", "手机号": "13800138000", "部门": "", "市场": "火星销售部",
           "岗位": "", "在职状态": "", "入职时间": "", "离职时间": "", "岗位编码": "",
           "门店编码": "", "missing": []}
    monkeypatch.setattr(quick_ocr, "_recheck_crop_text", lambda *a, **k: "上海OTC部")
    quick_ocr._recheck_unmapped_markets(str(img), object(), ["所在市场", "火星销售部"],
                                        boxes, [rec])
    assert rec["市场"] == "上海OTC部"
    assert rec.get("_mapping_missing") == []

    # 2) 复读后仍是火星销售部 → 确认不是识别错误，挂缺映射提醒
    rec2 = dict(rec); rec2["市场"] = "火星销售部"; rec2["_mapping_missing"] = ["火星销售部"]
    monkeypatch.setattr(quick_ocr, "_recheck_crop_text", lambda *a, **k: "火星销售部")
    quick_ocr._recheck_unmapped_markets(str(img), object(), ["所在市场", "火星销售部"],
                                        boxes, [rec2])
    assert rec2["_mapping_missing"] == ["火星销售部"]
