"""学校任务（DEV-C01）范围与草稿入参校验。

仅定义请求校验结构，不承载发布服务、版本快照、权限判定或任务规则策略；
数值边界均为输入资源上限，避免超大请求。
范围按用户已确认口径：学校管理员可为全校或本校所选课程之一发布任务，
起止日期为北京时间、含首尾两天。
"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas import Rules, Schema

# 单次请求可携带的课程 ID 上限（如前端仍按旧版序列化选项，会在此被拒绝）。
MAX_COURSE_IDS = 100


class TaskScope(Schema):
    """任务生效范围：全校（course_ids 必须为空）或本校指定课程（不得为空）。"""

    audience: Literal["school", "courses"]
    course_ids: list[UUID] = Field(default_factory=list, max_length=MAX_COURSE_IDS)
    starts_on: date
    ends_on: date

    @model_validator(mode="after")
    def coherent(self):
        if self.ends_on < self.starts_on:
            raise ValueError("任务结束日期不能早于开始日期")
        if self.audience == "school" and self.course_ids:
            raise ValueError("全校任务不得携带课程 ID")
        if self.audience == "courses" and not self.course_ids:
            raise ValueError("课程范围任务必须至少指定一门课程")
        if len(set(self.course_ids)) != len(self.course_ids):
            raise ValueError("课程 ID 不应重复")
        return self


class CampusDraftInput(Schema):
    """任务草稿；expected_version 用于与已发布版本做乐观并发校验。"""

    rules: Rules
    scope: TaskScope
    expected_version: int = Field(strict=True, ge=0)
    request_key: UUID
