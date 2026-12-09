"""个人计划（DEV-C02）草稿与确认入参校验。

仅定义请求校验结构，不承载计划生成策略、训练目标或时间跨度策略；
数值边界均为输入资源上限，避免超大请求。
"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.schemas import Schema, Target


class ScheduleItem(Schema):
    """单个日程项：训练日必须给出明确目标，休息日不得携带目标。"""

    date: date
    kind: Literal["train", "rest"]
    target: Target | None = None

    @model_validator(mode="after")
    def target_matches_kind(self):
        if self.kind == "train" and self.target is None:
            raise ValueError("训练项必须给出目标")
        if self.kind == "rest" and self.target is not None:
            raise ValueError("休息项不得携带训练目标")
        return self


class PlanDraftInput(Schema):
    """人工输入的计划草稿；version 字段用于与正式内容/日程做乐观并发校验。"""

    name: str = Field(min_length=1, max_length=100)
    goal: str = Field(min_length=1, max_length=500)
    items: list[ScheduleItem] = Field(min_length=1, max_length=366)
    plan_id: UUID | None = None
    expected_content_version: int = Field(default=0, strict=True, ge=0)
    expected_schedule_version: int = Field(default=0, strict=True, ge=0)
    request_key: UUID

    @field_validator("name", "goal")
    @classmethod
    def non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("不能为空白")
        return stripped

    @model_validator(mode="after")
    def chronological_with_training(self):
        dates = [item.date for item in self.items]
        if any(prev > curr for prev, curr in zip(dates, dates[1:])):
            raise ValueError("日程日期必须按时间不降序排列")
        if not any(item.kind == "train" for item in self.items):
            raise ValueError("计划至少包含一个训练项")
        return self


class PlanConfirmInput(Schema):
    """确认草稿时提交的版本前置条件；过期版本由服务层拒绝覆盖。"""

    expected_content_version: int = Field(strict=True, ge=0)
    expected_schedule_version: int = Field(strict=True, ge=0)
    request_key: UUID
