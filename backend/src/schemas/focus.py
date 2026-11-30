from pydantic import BaseModel, ConfigDict, Field


class StarEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    star_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")


class ConfirmationInput(StarEvent):
    preset_steps: float = Field(ge=-100000, le=100000)


class LateReportInput(StarEvent):
    note: str = Field(min_length=8, max_length=600)


class ScanReceiptInput(StarEvent):
    measured_steps: float = Field(ge=0, le=6000)
