from __future__ import annotations

import pytest

from framevoice.core.text_timing import (
    boundary_pause_prior_ms,
    english_syllables,
    syllable_count,
    timing_weight,
)


def test_chinese_syllables_count_one_per_character():
    assert syllable_count("今天天气不错") == 6.0
    assert syllable_count("第一句话。") == 4.0
    assert syllable_count("你好，世界！") == 4.0


def test_english_syllable_heuristic():
    assert english_syllables("hello") == 2
    assert english_syllables("world") == 1
    assert english_syllables("simple") == 2
    assert english_syllables("people") == 2
    assert english_syllables("beautiful") == 3
    assert english_syllables("wanted") == 2
    assert english_syllables("needed") == 2
    assert syllable_count("hello world") == 3.0


def test_digits_percent_currency_and_acronyms():
    assert syllable_count("2024年") == 5.0          # 二零二四年
    assert syllable_count("50%") == 5.0             # 百分之五十
    assert syllable_count("3.14") == 4.0            # 三点一四
    assert syllable_count("¥100元") == 4.0          # 元 + 一百 + 元
    assert syllable_count("API 接口") == 5.0        # A-P-I + 接口
    assert syllable_count("hello 2024") == 7.0      # hel-lo + two-o-four
    assert syllable_count("5km") == 3.0             # 五 + 千米


def test_chinese_numeral_reading_normalization():
    assert syllable_count("100元") == 3.0           # 一百元
    assert syllable_count("105个") == 5.0           # 一百零五个
    assert syllable_count("10个") == 2.0            # 十个
    assert syllable_count("12月") == 3.0            # 十二月
    assert syllable_count("10000人") == 3.0         # 一万人
    assert syllable_count("100000元") == 3.0        # 十万元
    assert syllable_count("1,000元") == 3.0         # 一千元
    assert syllable_count("第100名") == 4.0         # 第一百名
    assert syllable_count("10.5元") == 4.0          # 十点五元
    assert syllable_count("007号") == 4.0           # 零零七号（编号逐位读）
    assert syllable_count("2024年") == 5.0          # 二零二四年
    assert syllable_count("１２３个") == 6.0        # 一百二十三个（全角数字）
    assert syllable_count("123456789个") == 18.0    # 一亿二千三百四十五万六千七百八十九个


def test_pause_priors_and_timing_weight():
    assert boundary_pause_prior_ms("第一句话。") == 380.0
    assert boundary_pause_prior_ms("第一句话，") == 180.0
    assert boundary_pause_prior_ms("等等……") == 520.0
    assert boundary_pause_prior_ms("没有标点") == 0.0
    assert boundary_pause_prior_ms("带引号的句子。”") == 380.0
    assert timing_weight("") == pytest.approx(0.1)
    assert timing_weight("今天天气不错") == pytest.approx(6.0)


def test_er_hua_light_tone_and_english_weak_word_weights():
    # 儿化合音少算 1 个独立音节；非儿化词仍按 1 音节
    assert syllable_count("一会儿") == 2.0
    assert syllable_count("这儿真好玩") == 4.0
    assert syllable_count("儿童") == 2.0
    assert syllable_count("儿子") == 2.0
    # 轻声助词 syllable_count 仍为 1，但 timing_weight 按 0.65 倍降权
    assert syllable_count("好的吗") == 3.0
    assert timing_weight("好的吗") == pytest.approx(2.3)
    assert timing_weight("the book") == pytest.approx(1.7)
    assert timing_weight("THE API") == pytest.approx(6.0)  # 全大写缩写逐字母读，不降权
