from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

Positive = Annotated[float, Field(gt=0, le=100000, allow_inf_nan=False)]
Seq = Annotated[int, Field(strict=True, ge=0, le=100000)]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("*", mode="after")
    @classmethod
    def normalize_time(cls, value):
        return value.astimezone(timezone.utc) if isinstance(value, datetime) else value


class Location(Schema):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class Checkpoint(Location):
    radius_m: float = Field(ge=2, le=100)


class LapConfig(Schema):
    checkpoints: list[Checkpoint] = Field(min_length=4, max_length=4)
    direction: Literal["forward", "reverse"] = "forward"
    debounce_seconds: float = Field(default=2, ge=0, le=30)

    @model_validator(mode="after")
    def no_overlap(self):
        from app.calculation import haversine

        for i, a in enumerate(self.checkpoints):
            for b in self.checkpoints[i + 1 :]:
                if haversine(a.model_dump(), b.model_dump()) <= 1.3 * (
                    a.radius_m + b.radius_m
                ):
                    raise ValueError("检查区域及迟滞边界不能重叠")
        return self


class TimeWindow(Schema):
    start_minute: int = Field(ge=0, le=1439)
    end_minute: int = Field(ge=1, le=1440)

    @model_validator(mode="after")
    def nonempty(self):
        if self.start_minute == self.end_minute:
            raise ValueError("时间窗不能为空；全天使用 0 至 1440")
        return self


class Rules(Schema):
    recognized_venue_ids: list[UUID] = Field(min_length=1, max_length=50)
    min_distance_m: float = Field(default=1000, ge=100, le=50000)
    min_laps: int = Field(default=0, ge=0, le=200)
    min_pace_s_per_km: float | None = Field(default=None, ge=120, le=1800)
    max_pace_s_per_km: float | None = Field(default=None, ge=120, le=1800)
    daily_limit: int = Field(default=1, ge=1, le=10)
    timing_basis: Literal["elapsed", "moving"] = "elapsed"
    distance_basis: Literal["gps", "laps"] = "gps"
    lap_length_m: float | None = Field(default=None, ge=100, le=2000)
    requires_uninterrupted: bool = False
    time_windows: list[TimeWindow] = Field(min_length=1, max_length=8)
    days_of_week: list[int] = Field(
        default_factory=lambda: list(range(1, 8)), min_length=1, max_length=7
    )
    target_runs: int = Field(default=1, ge=1, le=1000)
    target_distance_m: float | None = Field(default=None, gt=0, le=1000000)

    @model_validator(mode="after")
    def coherent(self):
        if any(d < 1 or d > 7 for d in self.days_of_week):
            raise ValueError("星期范围为 1 至 7")
        if (
            self.min_pace_s_per_km
            and self.max_pace_s_per_km
            and self.min_pace_s_per_km > self.max_pace_s_per_km
        ):
            raise ValueError("配速区间上下界颠倒")
        if self.distance_basis == "laps" and self.lap_length_m is None:
            raise ValueError("圈数距离口径必须配置圈长")
        if len(set(self.recognized_venue_ids)) != len(self.recognized_venue_ids):
            raise ValueError("场地 ID 不应重复")
        return self


class MockLogin(Schema):
    mock_subject: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")


class WechatLogin(Schema):
    code: str = Field(min_length=1, max_length=256)


class AdminLogin(Schema):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class ProfilePatch(Schema):
    school_id: UUID | None = None
    height_cm: float | None = Field(default=None, ge=50, le=250)
    weight_kg: float | None = Field(default=None, ge=20, le=300)
    goal: str | None = Field(default=None, max_length=300)
    experience: Literal["beginner", "regular", "experienced"] | None = None


class Target(Schema):
    distance_m: Positive | None = None
    duration_s: Annotated[int, Field(ge=60, le=21600)] | None = None
    min_pace_s_per_km: float | None = Field(default=None, ge=120, le=1800)
    max_pace_s_per_km: float | None = Field(default=None, ge=120, le=1800)

    @model_validator(mode="after")
    def meaningful(self):
        if self.distance_m is None and self.duration_s is None:
            raise ValueError("至少设置距离或时长")
        if (
            self.min_pace_s_per_km
            and self.max_pace_s_per_km
            and self.min_pace_s_per_km > self.max_pace_s_per_km
        ):
            raise ValueError("配速区间上下界颠倒")
        return self


class PlanInput(Schema):
    name: str = Field(min_length=1, max_length=100)
    target: Target


class SchoolInput(Schema):
    name: str = Field(min_length=1, max_length=100)
    is_demo: bool = True


class VenueInput(Schema):
    school_id: UUID
    name: str = Field(min_length=1, max_length=100)
    coordinate_system: Literal["GCJ02"] = "GCJ02"
    entrance: Location
    boundary: list[Location] = Field(min_length=3, max_length=50)
    opening_status: Literal["open", "closed", "unknown"] = "unknown"
    opening_hours: list[TimeWindow] = Field(default_factory=list, max_length=8)
    external_access: Literal["allowed", "internal", "unknown"] = "unknown"
    verified: bool = False
    source_note: str | None = Field(default=None, max_length=300)
    lap_config: LapConfig | None = None

    @model_validator(mode="after")
    def polygon_valid(self):
        from app.calculation import inside, valid_polygon

        points = [p.model_dump() for p in self.boundary]
        if not valid_polygon(points):
            raise ValueError("场地边界必须是无自交、面积非零的多边形")
        if self.lap_config and any(
            not inside(p.model_dump(), points) for p in self.lap_config.checkpoints
        ):
            raise ValueError("检查区域中心必须位于场地内")
        return self


class NoticeInput(Schema):
    message: str = Field(min_length=1, max_length=500)
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    closes_venue: bool = True

    @model_validator(mode="after")
    def ordered(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("结束时间必须晚于开始时间")
        return self


class CampusPlanInput(Schema):
    school_id: UUID
    name: str = Field(min_length=1, max_length=100)


class RunStart(Schema):
    personal_plan_item_id: UUID | None = None
    personal_schedule_version: int | None = Field(default=None, strict=True, ge=0)
    client_uuid: UUID
    mode: Literal["free", "custom", "campus"]
    started_at: AwareDatetime
    venue_id: UUID | None = None
    plan_version_id: UUID | None = None
    user_plan_id: UUID | None = None
    recording_source: Literal["foreground", "replay"] = "foreground"
    cached_target: Target | None = None

    @model_validator(mode="after")
    def plan_for_mode(self):
        if (self.mode == "campus") != (self.plan_version_id is not None):
            raise ValueError("校园模式必须且仅能绑定校园计划版本")
        if (self.mode == "custom") != (
            self.user_plan_id is not None
            or (self.personal_plan_item_id is not None and self.mode == "custom")
        ):
            raise ValueError("自定模式必须且仅能绑定个人计划")
        if self.mode == "campus" and not self.venue_id:
            raise ValueError("校园模式必须指定场地")
        if (self.personal_plan_item_id is None) != (
            self.personal_schedule_version is None
        ):
            raise ValueError("日程项与日程版本必须一起提供")
        if self.personal_plan_item_id is not None and (
            self.mode == "free"
            or self.user_plan_id is not None
            or self.cached_target is not None
        ):
            raise ValueError("日程关联仅用于计划跑或校园跑，不接受离线自定目标")
        if self.cached_target is not None and self.mode != "custom":
            raise ValueError("离线自定目标仅适用于自定模式")
        return self


class PointInput(Location):
    seq: Annotated[int, Field(strict=True, ge=1, le=100000)]
    collected_at: AwareDatetime
    accuracy: float = Field(ge=0, le=10000)
    speed_mps: float | None = Field(default=None, ge=0, le=100)


class PointsBatch(Schema):
    points: list[PointInput] = Field(min_length=1, max_length=500)


class EventInput(Schema):
    seq: Annotated[int, Field(strict=True, ge=1, le=100000)]
    event_id: UUID
    occurred_at: AwareDatetime
    kind: Literal["pause", "resume", "hide", "show", "location_gap"]


class EventsBatch(Schema):
    events: list[EventInput] = Field(min_length=1, max_length=100)


class RunFinish(Schema):
    ended_at: AwareDatetime
    last_point_seq: Seq
    last_event_seq: Seq


class ReasonInput(Schema):
    reason: str = Field(min_length=1, max_length=500)


class StatisticsOutput(Schema):
    algorithm_version: str
    parameters: dict
    recorded_distance_m: float
    effective_distance_m: float
    elapsed_s: float
    moving_s: float
    paused_s: float
    average_pace_s_per_km: float | None
    smoothed_pace_s_per_km: float | None
    splits: list[dict]
    lap_count: int | None
    calories_kcal: float | None
    calorie_basis: str | None
    quality_flags: list[str]
    point_quality: dict[str, list[str]]
    processed_segments: list[list[int]] = []


class RunOutput(Schema):
    id: UUID
    client_uuid: UUID
    mode: Literal["free", "custom", "campus"]
    state: Literal["running", "paused", "awaiting_upload", "completed", "abandoned"]
    started_at: AwareDatetime
    ended_at: AwareDatetime | None
    venue_id: UUID | None
    plan_version_id: UUID | None
    snapshot: dict
    statistics: StatisticsOutput | None
    decision: dict | None
    validity: dict
    extensions: dict


class MissingSequences(Schema):
    ranges: list[list[int]]
    missing_count: int
    truncated: bool


class FinishOutput(Schema):
    run: RunOutput
    missing_points: MissingSequences
    missing_events: MissingSequences


class HeatOutput(Schema):
    venue_id: UUID
    is_demo: bool
    active_sample_count: int
    as_of: AwareDatetime
    newest_sample_at: AwareDatetime | None
    freshness: Literal["fresh", "stale", "unknown"]
    sample_status: Literal["insufficient", "expired", "no_samples"]
    relative_level: str | None
    baseline_version: str | None
    window_seconds: int
    suggested_refresh_seconds: int
    algorithm_version: str
    calibrated: bool
    notice: str
