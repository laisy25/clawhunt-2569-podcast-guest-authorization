"""授权书模板：5 个栏位齐全、空白可填、不含任何真实主体信息。"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "docs" / "guest-authorization-template.md"
REQUIRED_FIELDS = ("声音使用范围", "肖像使用范围", "节目使用范围", "使用渠道", "授权期限")


def _text() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


def test_template_exists_and_is_utf8_markdown():
    assert TEMPLATE.is_file()
    assert _text().startswith("# 嘉宾授权书")


def test_five_required_fields_present():
    """验收点 3：模板必须含声音、肖像、节目使用范围、使用渠道、期限 5 个栏位。"""
    text = _text()
    missing = [field for field in REQUIRED_FIELDS if field not in text]
    assert missing == []


def test_fields_are_blank_fillable_rows():
    lines = [line for line in _text().splitlines() if "________" in line]
    assert len(lines) >= 10
    assert any("生效日期" in line for line in lines)
    assert any("到期日期" in line for line in lines)
    assert any("嘉宾姓名" in line for line in lines)


def test_all_four_channels_listed():
    text = _text()
    for channel in ("mini_program", "podcast_platforms", "official_account", "video_channel"):
        assert channel in text
    for label in ("小程序", "播客平台", "公众号", "视频号"):
        assert label in text


def test_scope_semantics_and_revocation_documented():
    text = _text()
    assert "未勾选" in text and "不授权" in text
    assert "撤销" in text
    assert "长期授权" in text


def test_valid_until_blank_means_perpetual():
    """期限栏位必须写明"留空表示长期"，扫描任务才能把空值当作长期授权。"""
    lines = [line for line in _text().splitlines() if "到期日期" in line]
    assert lines, "模板缺少到期日期栏位"
    assert "留空" in lines[0] and "长期" in lines[0]


def test_no_real_personal_or_company_data():
    text = _text()
    assert re.search(r"1[3-9]\d{9}", text) is None, "模板不应出现真实手机号"
    assert re.search(r"\b\d{17}[\dXx]\b", text) is None, "模板不应出现身份证号"
    assert re.search(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}", text) is None, "模板不应出现真实邮箱"
    assert "有限公司" not in text, "模板不应出现具体企业名"
