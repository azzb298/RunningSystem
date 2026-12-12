"""严格的多日计划模型输出契约（DEV-E02 任务 A）。

本模块是**纯函数式契约层**：不访问数据库、不访问网络、不发布任何内容，
也不携带任何训练学（生理）默认值。这里只回答一个问题：

    给定“调用方信任的约束 + 调用方信任的检索证据（chunk ID）”，
    模型返回的这段 JSON 是否可以成为一个**待人工确认的草稿值**？

设计要点（与 KB 约定一致）：

* 严格形状：禁止额外字段、禁止布尔/字符串被强制转换为数值、
  禁止 ``NaN``/``Infinity`` 等非有限数值；重复 JSON 键一律拒绝。
* 数值边界来自调用方 ``PlanConstraints``，本模块不提供 defaults。
* 日期/目标/训练日/休息日/连续训练检查是**参数执行**，
  不是固化的训练政策；是否要求全区间覆盖也由调用方决定。
* 目标字段与既有 ``app.schemas.Target`` 兼容（距离 > 0，
  时长为整数秒 60..21600），以便后续任务持久化/确认时不会二次失败；
  调用方给出的更严格上限独立执行。
* 引用只能指向本次随请求提供的检索 ID；检索为空时允许空引用，
  但必须显式给出“缺少证据”提示，绝不凭空编造来源。
* 输出仅仅是 ``ValidatedGeneratedPlan`` 值对象，不代表已发布、
  已确认或可执行的动作。确认与版本校验属于后续任务。
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

# ---------------------------------------------------------------------------
# 资源上限（仅防止超大请求/响应，不是训练策略）
# ---------------------------------------------------------------------------

MAX_ITEMS = 366
MAX_CITATIONS = 32
MAX_REASON_CHARS = 500
MAX_NAME_CHARS = 100
MAX_GOAL_CHARS = 500
MAX_CHUNK_ID_CHARS = 120
MAX_ALLOWED_TRAINING_DATES = 366
MAX_CONSECUTIVE_DAYS = 366

# 与既有 ``app.schemas.Target`` 对齐的结构边界（不是训练政策）：
# 距离为有限正数；时长为整数秒，范围 60..21600。
MAX_TARGET_DISTANCE_M = 100000
MIN_TARGET_DURATION_S = 60
MAX_TARGET_DURATION_S = 21600

PLAN_OUTPUT_FIELDS = ("name", "goal", "items", "reason", "citations")
PLAN_ITEM_FIELDS = ("date", "kind", "target")
EVIDENCE_NOTICE = (
    "未检索到可用知识证据：本次计划不引用任何来源，需用户确认后再使用。"
)

STRICT_CONFIG = ConfigDict(
    extra="forbid", strict=True, allow_inf_nan=False, frozen=True
)
NonEmptyText = Annotated[str, Field(min_length=1)]
# 调用方给出的会话上限：必须是有限正数，仍须是严格数值类型。
PositiveBound = Annotated[
    StrictFloat, Field(gt=0, le=100000, allow_inf_nan=False)
]


class PlanContractError(ValueError):
    """受控的契约失败；``code`` 是稳定分类，消息只含分类名与分类码。"""

    def __init__(self, kind: str, code: str):
        super().__init__(f"{kind}: {code}")
        self.kind = kind
        self.code = code


# ---------------------------------------------------------------------------
# 调用方自有约束（无默认值，必须完整且自洽）
# ---------------------------------------------------------------------------


def _plain_date(value, label: str) -> date:
    """仅接受 ``date``（非 datetime/bool）或可信调用方给出的 ISO 日期。"""

    if isinstance(value, (datetime, bool)):
        raise PlanContractError("constraints", f"{label}_must_be_date")
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) == 10:
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            raise PlanContractError(
                "constraints", f"{label}_must_be_iso_date"
            ) from None
        if parsed.isoformat() != value:
            raise PlanContractError(
                "constraints", f"{label}_must_be_iso_date"
            )
        return parsed
    raise PlanContractError("constraints", f"{label}_must_be_date")


def _date_tuple(value, label: str) -> tuple[date, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise PlanContractError("constraints", f"{label}_must_be_list")
    if len(value) > MAX_ALLOWED_TRAINING_DATES:
        raise PlanContractError("constraints", f"{label}_too_many")
    return tuple(_plain_date(item, "members") for item in value)


class PlanConstraints(BaseModel):
    """调用方显式给出的约束数据；没有默认值，缺失即拒绝。

    * ``start_date`` / ``end_date``：闭区间，计划项日期必须落在其中；
      区间长度不得超过 ``MAX_ITEMS``，否则直接拒绝（不物化日期）。
    * ``allowed_training_dates``：允许训练的日期集合（非空，均在区间内，
      去重）。训练项只能出现在这里。
    * ``rest_dates``：显式给出的休息日（均在区间内，去重，且不能同时是
      允许训练日）；**无论覆盖要求如何**，这些天若出现在输出中必须是
      休息项，且不得缺失。
    * ``max_session_distance_m`` / ``max_session_duration_s``：单次上限。
    * ``max_consecutive_training_days``：**实际输出**中相邻训练项的连续上限。
    * ``require_full_coverage``：严格布尔，为真时区间内每天都必须出现一项。
    * ``max_rest_days``：可选，休息项数量上限（由调用方决定，无默认）。
    """

    model_config = STRICT_CONFIG

    start_date: date
    end_date: date
    allowed_training_dates: tuple[date, ...] = Field(
        min_length=1, max_length=MAX_ALLOWED_TRAINING_DATES
    )
    rest_dates: tuple[date, ...] = Field(
        default=(), max_length=MAX_ALLOWED_TRAINING_DATES
    )
    max_session_distance_m: PositiveBound
    max_session_duration_s: PositiveBound
    max_consecutive_training_days: StrictInt = Field(
        ge=1, le=MAX_CONSECUTIVE_DAYS
    )
    require_full_coverage: StrictBool
    max_rest_days: StrictInt | None = Field(default=None, ge=0, le=MAX_ITEMS)

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def plain_boundary_dates(cls, value):
        return _plain_date(value, "boundary")

    @field_validator("allowed_training_dates", "rest_dates", mode="before")
    @classmethod
    def plain_member_dates(cls, value):
        return _date_tuple(value, "members")

    @model_validator(mode="after")
    def consistent(self):
        if self.start_date > self.end_date:
            raise ValueError("约束区间起点不能晚于终点")
        span = (self.end_date - self.start_date).days + 1
        if span > MAX_ITEMS:
            raise ValueError("约束区间超过上限")
        allowed = self.allowed_training_dates
        if len(set(allowed)) != len(allowed):
            raise ValueError("允许训练日期不能重复")
        if any(not self.start_date <= day <= self.end_date for day in allowed):
            raise ValueError("允许训练日期必须位于约束区间内")
        rest = self.rest_dates
        if len(set(rest)) != len(rest):
            raise ValueError("休息日期不能重复")
        if any(not self.start_date <= day <= self.end_date for day in rest):
            raise ValueError("休息日期必须位于约束区间内")
        if set(rest) & set(allowed):
            raise ValueError("同一天不能既允许训练又指定为休息日")
        if not allowed:
            raise ValueError("至少需要一个允许训练日期")
        return self

    @property
    def span_days(self) -> int:
        return (self.end_date - self.start_date).days + 1

    @property
    def all_dates(self) -> tuple[date, ...]:
        """区间内全部日期；区间已由模型校验限制在 ``MAX_ITEMS`` 以内。"""

        return tuple(
            self.start_date + timedelta(days=i) for i in range(self.span_days)
        )


# ---------------------------------------------------------------------------
# 检索证据：只信任调用方给出的 chunk ID
# ---------------------------------------------------------------------------


def _chunk_id(value) -> str:
    if not isinstance(value, str):
        raise PlanContractError("citations", "citation_not_string")
    if value != value.strip() or not value:
        raise PlanContractError("citations", "citation_not_string")
    if len(value) > MAX_CHUNK_ID_CHARS:
        raise PlanContractError("citations", "citation_too_long")
    return value


def normalize_citations(citations) -> tuple[str, ...]:
    """可信的检索 ID 列表：去重并保序，数量受 ``MAX_CITATIONS`` 限制。

    空/缺失（``None``）表示“无检索证据”。
    """

    if citations is None:
        return ()
    if isinstance(citations, (str, bytes)) or not isinstance(
        citations, (list, tuple)
    ):
        raise PlanContractError("citations", "citations_must_be_list")
    if len(citations) > MAX_CITATIONS:
        raise PlanContractError("citations", "too_many_citations")
    seen: dict[str, None] = {}
    for item in citations:
        seen.setdefault(_chunk_id(item), None)
    return tuple(seen)


def _id_corpus(citations) -> frozenset[str]:
    """校验入口专用的检索 ID 集合。

    与 :func:`normalize_citations` 使用**完全相同**的数量上限与 ID 校验，
    因此该入口不会绕过引用数量保护（集合同样支持，但数量仍受限）。
    """

    if not isinstance(citations, (list, tuple, set, frozenset)):
        # 字符串直接交给 normalize，以便给出稳定的受控错误码。
        normalize_citations(citations)
        raise PlanContractError("citations", "citations_must_be_list")
    if len(citations) > MAX_CITATIONS:
        raise PlanContractError("citations", "too_many_citations")
    return frozenset(normalize_citations(list(citations)))


# ---------------------------------------------------------------------------
# 模型输出形状（严格）
# ---------------------------------------------------------------------------


class _StrictPlanModel(BaseModel):
    model_config = STRICT_CONFIG


class GeneratedPlanTarget(_StrictPlanModel):
    """与既有 ``app.schemas.Target`` 兼容的子集；布尔与字符串一律拒绝。

    至少给出距离或时长之一（不接受零值伪训练目标）。
    注意：``app.schemas.Target.max_speed_mps`` 是派生字段，模型输出
    不得提供它（额外字段即拒绝）。
    """

    distance_m: Annotated[
        StrictFloat, Field(gt=0, le=MAX_TARGET_DISTANCE_M, allow_inf_nan=False)
    ] | None = None
    duration_s: Annotated[
        StrictInt,
        Field(ge=MIN_TARGET_DURATION_S, le=MAX_TARGET_DURATION_S),
    ] | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if self.distance_m is None and self.duration_s is None:
            raise ValueError("目标至少需要距离或时长之一")
        return self


class GeneratedPlanItem(_StrictPlanModel):
    """``date`` 仅接受 ISO ``YYYY-MM-DD`` 字符串（不接受 datetime、时间戳）。"""

    date: date
    kind: Literal["train", "rest"]
    target: GeneratedPlanTarget | None = None

    @field_validator("date", mode="before")
    @classmethod
    def iso_string_only(cls, value):
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError("日期必须是 ISO 日期字符串")
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            raise ValueError("日期必须是 ISO 日期字符串") from None
        if parsed.isoformat() != value:
            raise ValueError("日期必须是 ISO 日期字符串")
        return parsed

    @model_validator(mode="after")
    def target_matches_kind(self):
        if self.kind == "train" and self.target is None:
            raise ValueError("训练项必须给出目标")
        if self.kind == "rest" and self.target is not None:
            raise ValueError("休息项不得携带目标")
        return self


class GeneratedPlanOutput(_StrictPlanModel):
    """模型 JSON 的完整严格形状；仅允许这五个顶层字段。"""

    name: NonEmptyText = Field(max_length=MAX_NAME_CHARS)
    goal: NonEmptyText = Field(max_length=MAX_GOAL_CHARS)
    items: list[GeneratedPlanItem] = Field(min_length=1, max_length=MAX_ITEMS)
    reason: NonEmptyText = Field(max_length=MAX_REASON_CHARS)
    citations: list[NonEmptyText] = Field(
        default_factory=list, max_length=MAX_CITATIONS
    )

    @field_validator("name", "goal", "reason", mode="before")
    @classmethod
    def non_blank_text(cls, value):
        if not isinstance(value, str):
            raise ValueError("必须是字符串")
        if not value.strip():
            raise ValueError("不能为空白")
        return value

    @field_validator("citations", mode="before")
    @classmethod
    def string_ids(cls, value):
        if not isinstance(value, list):
            raise ValueError("引用必须是列表")
        if len(value) > MAX_CITATIONS:
            raise ValueError("引用数量超过上限")
        for item in value:
            if not isinstance(item, str):
                raise ValueError("引用必须是字符串")
        return value


# ---------------------------------------------------------------------------
# 校验结果（仅草稿值，无发布语义）
# ---------------------------------------------------------------------------


class ValidatedPlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    date: date
    kind: Literal["train", "rest"]
    distance_m: float | None
    duration_s: int | None


class ValidatedGeneratedPlan(BaseModel):
    """经过严格校验的计划草稿；``status`` 永远是 ``generated_draft``。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["generated_draft"] = "generated_draft"
    name: str
    goal: str
    items: tuple[ValidatedPlanItem, ...]
    reason: str
    citations: tuple[str, ...]
    missing_evidence: bool
    evidence_notice: str | None
    requires_user_confirmation: Literal[True] = True


def _distance(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlanContractError("output", "target_not_number")
    try:
        if not math.isfinite(value):
            raise PlanContractError("output", "target_not_finite")
    except OverflowError:
        raise PlanContractError("output", "target_not_finite") from None
    if not value > 0:
        raise PlanContractError("output", "target_distance_not_positive")
    return float(value)


def _duration(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlanContractError("output", "target_duration_not_integer")
    if not MIN_TARGET_DURATION_S <= value <= MAX_TARGET_DURATION_S:
        raise PlanContractError("output", "target_duration_out_of_bounds")
    return value


def _check_citations(output: GeneratedPlanOutput, retrieved: frozenset[str]) -> bool:
    """引用必须是本次提供的检索 ID；返回是否需要“缺少证据”提示。"""

    for cited in output.citations:
        if cited not in retrieved:
            raise PlanContractError("citations", "citation_not_retrieved")
    return not output.citations


#: 契约失败分类码（形状/日程/目标/引用）。便于调用方做稳定映射。
CONTRACT_CODES = frozenset(
    {
        "invalid_output",
        "date_out_of_interval",
        "not_chronological",
        "duplicate_date",
        "rest_day_not_rest",
        "training_on_disallowed_date",
        "no_training_item",
        "distance_above_limit",
        "duration_above_limit",
        "consecutive_training_exceeded",
        "too_many_rest_days",
        "rest_day_missing",
        "interval_not_covered",
        "citation_not_retrieved",
    }
)


def _parse_output(value) -> GeneratedPlanOutput:
    if isinstance(value, GeneratedPlanOutput):
        return value
    if isinstance(value, BaseModel):
        raise PlanContractError("output", "unexpected_model")
    # 只接受 ``dict``（已解析 JSON），不接受原始字节/字符串；
    # 适配器负责先用拒绝 NaN/重复键的解析器把文本变成 dict。
    if not isinstance(value, dict):
        raise PlanContractError("output", "invalid_output")
    try:
        return GeneratedPlanOutput.model_validate(value)
    except ValidationError:
        raise PlanContractError("output", "invalid_output") from None
    except (TypeError, ValueError, RecursionError):
        raise PlanContractError("output", "invalid_output") from None


def parse_output_json(text):
    """把模型内容文本解析成严格 JSON 值；拒绝 NaN/Infinity 与重复键。

    适配器使用此函数后仍需调用 :func:`validate_generated_plan`。
    """

    def _reject_constant(_name: str):
        raise ValueError("nonfinite constant")

    def _unique_pairs(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = item
        return result

    if not isinstance(text, str):
        raise PlanContractError("output", "content_missing")
    try:
        return json.loads(
            text, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs
        )
    except (ValueError, RecursionError):
        raise PlanContractError("output", "content_invalid_json") from None


def parse_constraints(value) -> PlanConstraints:
    """把 mapping 转成 :class:`PlanConstraints`；任何问题都是受控错误。"""

    if isinstance(value, PlanConstraints):
        return value
    if not isinstance(value, dict):
        raise PlanContractError("constraints", "invalid_constraints")
    try:
        return PlanConstraints.model_validate(value)
    except (ValidationError, TypeError, ValueError, RecursionError):
        raise PlanContractError("constraints", "invalid_constraints") from None


def _coerce_constraints(constraints) -> PlanConstraints:
    return parse_constraints(constraints)


def validate_generated_plan(
    value, constraints, citations
) -> ValidatedGeneratedPlan:
    """校验模型输出并返回 :class:`ValidatedGeneratedPlan`（纯函数）。

    :param value: 来自模型的 JSON 值（``dict``）或已解析的
        :class:`GeneratedPlanOutput`；其他类型一律拒绝。
    :param constraints: :class:`PlanConstraints` 或等价 mapping。
    :param citations: 本次提供给模型的检索 chunk ID 序列（可信输入）。
    :raises PlanContractError: 任何形状/约束/引用问题；消息只含分类码。
    """

    constraints = _coerce_constraints(constraints)
    retrieved = _id_corpus(citations)
    output = _parse_output(value)
    missing_evidence = _check_citations(output, retrieved)

    allowed = frozenset(constraints.allowed_training_dates)
    rest = frozenset(constraints.rest_dates)
    # 先校验每个日期的区间/训练日/休息日一致性，再要求整体按日期升序，
    # 这样错误分类对调用方稳定且准确。
    for item in output.items:
        if not constraints.start_date <= item.date <= constraints.end_date:
            raise PlanContractError("schedule", "date_out_of_interval")
        if item.kind == "train" and item.date in rest:
            raise PlanContractError("schedule", "rest_day_not_rest")
        if item.kind == "train" and item.date not in allowed:
            raise PlanContractError("schedule", "training_on_disallowed_date")
    ordered = [item.date for item in output.items]
    if ordered != sorted(ordered):
        raise PlanContractError("schedule", "not_chronological")

    by_date: dict[date, ValidatedPlanItem] = {}
    items: list[ValidatedPlanItem] = []
    for item in output.items:
        if not constraints.start_date <= item.date <= constraints.end_date:
            raise PlanContractError("schedule", "date_out_of_interval")
        if item.date in rest and item.kind != "rest":
            raise PlanContractError("schedule", "rest_day_not_rest")
        if item.kind == "train":
            if item.date not in allowed:
                raise PlanContractError(
                    "schedule", "training_on_disallowed_date"
                )
            target = item.target
            if target is None:  # 形状已保证，防御性保留
                raise PlanContractError("output", "invalid_output")
            distance = _distance(target.distance_m)
            duration = _duration(target.duration_s)
            if (
                distance is not None
                and distance > constraints.max_session_distance_m
            ):
                raise PlanContractError("target", "distance_above_limit")
            if (
                duration is not None
                and duration > constraints.max_session_duration_s
            ):
                raise PlanContractError("target", "duration_above_limit")
        else:
            distance = duration = None
        if item.date in by_date:
            raise PlanContractError("schedule", "duplicate_date")
        validated = ValidatedPlanItem(
            date=item.date,
            kind=item.kind,
            distance_m=distance,
            duration_s=duration,
        )
        by_date[item.date] = validated
        items.append(validated)

    if not any(item.kind == "train" for item in items):
        raise PlanContractError("schedule", "no_training_item")

    # 显式休息日必须在输出中出现为休息项，与覆盖要求无关。
    if any(day not in by_date for day in rest):
        raise PlanContractError("schedule", "rest_day_missing")

    rest_count = sum(1 for item in items if item.kind == "rest")
    if (
        constraints.max_rest_days is not None
        and rest_count > constraints.max_rest_days
    ):
        raise PlanContractError("schedule", "too_many_rest_days")

    if constraints.require_full_coverage and set(by_date) != set(
        constraints.all_dates
    ):
        raise PlanContractError("schedule", "interval_not_covered")

    # 连续训练上限按**实际输出**的训练项计数（不是按可用日期计数），
    # 因此“可用一周但选择隔天训练”不会被误判。
    run = 0
    previous_train: date | None = None
    for validated in items:
        if validated.kind != "train":
            continue
        if (
            previous_train is not None
            and (validated.date - previous_train).days == 1
        ):
            run += 1
        else:
            run = 1
        previous_train = validated.date
        if run > constraints.max_consecutive_training_days:
            raise PlanContractError(
                "schedule", "consecutive_training_exceeded"
            )

    return ValidatedGeneratedPlan(
        name=output.name.strip(),
        goal=output.goal.strip(),
        items=tuple(items),
        reason=output.reason.strip(),
        citations=tuple(dict.fromkeys(output.citations)),
        missing_evidence=missing_evidence,
        evidence_notice=EVIDENCE_NOTICE if missing_evidence else None,
    )
