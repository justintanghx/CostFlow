# CostFlow 颜色设计语言 (Color Legend)

> 原则（owner 2026-06-06）：**一个含义一种颜色，不要五颜六色**。
> 唯一定义在代码 [`costflow/ui_colors.py`](../costflow/ui_colors.py)（`LEGEND` 常量）；本文件随之同步。

## 数据展示栏主色（6 种）

| 颜色 | 常量 | 十六进制 | 含义 |
|---|---|---|---|
| 浅蓝 | `LEVEL_L1` | `#E3F2FD` | 一级行（多项目汇总行）底色 |
| 淡绿 | `LEVEL_SUB` | `#C8E6C9` | **二级 + 三级**拆分子行底色（同一种色）。旧值 `#BBDEFB` 与科目/供应商/指标视角蓝系底色重复难以分辨，改为淡绿（完全未被其他视角占用）。 |
| 紫 | `USER_MODIFIED` | `#E1BEE7` | **用户手动修改/补充过**的任一单元格 |
| 黄 | `RECOGNITION_UNMATCHED` | `#FFF59D` | 识别项目名称 / 识别供应商名称 **有误**（无法对应标准库 / 多义），待确认 |
| 灰 | `RECOGNITION_EMPTY` | `#E0E0E0` | 识别项目名称 / 识别供应商名称 **为空** |
| 红 | `WARN` | `#FFCDD2` | 金额 / 数量 / 合计不一致，需**复核** |

无需拆分行（level 0）底色为白 `#FFFFFF`（`LEVEL_L0`）。

## 同一单元格命中多个状态时的优先级（高 → 低）

```
复核红(WARN) > 用户修改(USER_MODIFIED) > 识别为空(RECOGNITION_EMPTY)
            > 识别有误(RECOGNITION_UNMATCHED) > 行层级底色(LEVEL_*)
```

识别项目名称 / 识别供应商名称列上色逻辑（presenter `_populate`）：
- 用户人工确认/修改过（state=`user`）→ 紫；
- 显示为「空项目名称 / 空供应商名称」→ 灰；
- 有名字但无法对应标准库（unmatched / ambiguous）→ 黄；
- 成功匹配标准库 → 不上色（保持行层级底色）。

## 结构色（非数据格告警，保留）

| 常量 | 十六进制 | 用途 |
|---|---|---|
| `UNCONFIRMED_BG` / `UNCONFIRMED_FG` | `#FCE8E6` / `#B3261E` | 成本汇总「未确认/未识别」项目行 |
| `SUGGESTION` / `FOOTER_BG` | `#FFF8E1` | 系统建议 / 表尾合计行底色 |
| `FOOTER_FG` | `#3C2A00` | 表尾合计文字 |
| `OVERPAID_BG` / `OVERPAID_FG` | `#F44336` / `#FFFFFF` | 累计已付超过合同金额（超付） |
| `DANGER_FG` | `#B71C1C` | 未确认合同金额 / 预算超支等强提示文字 |

## 兼容别名（旧代码仍可引用，值已统一）

- `LEVEL_L2`、`LEVEL_L3` → `LEVEL_SUB`
- `USER_EDITED`、`USER_SUPPLEMENT` → `USER_MODIFIED`
- `RECOGNITION_PENDING` → `RECOGNITION_UNMATCHED`
