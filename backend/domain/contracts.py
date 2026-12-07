"""Inputs for darkroom fit, measured channels and exposed paper pairs."""
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel,ConfigDict,Field

Code = Annotated[str, Field(min_length=2,max_length=45,pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]+$")]
Signal = Annotated[float,Field(ge=0,le=100,multiple_of=.0001)]


class PaperClass(StrEnum):
    GRADED = "graded_fb"
    VARIABLE = "vc_rc"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid",allow_inf_nan=False)


class TrialInput(Input):
    code: Code
    room: Code
    current_serial: Code
    candidate_serial: Code
    paper_batch: Code


class Signals(Input):
    blue: Signal
    green: Signal
    red: Signal
    minutes: float = Field(gt=0,le=45,multiple_of=.01)


class CalibrateInput(Signals):
    sample_ref: Code
    paper_class: PaperClass
    measured_fog: float = Field(ge=0,le=1)


class PhotometerInput(Signals):
    meter_ref: Code


class CouponInput(Input):
    meter_run: int = Field(gt=0)
    paper_batch: Code
    control_ref: Code
    exposed_ref: Code
    control_density: float = Field(ge=0,le=3,multiple_of=.0001)
    exposed_density: float = Field(ge=0,le=3,multiple_of=.0001)


class ReleaseInput(Input):
    job_id: int = Field(gt=0)
    exposure: int = Field(gt=0)
    fitted_serial: Code
    seating_ref: Code
