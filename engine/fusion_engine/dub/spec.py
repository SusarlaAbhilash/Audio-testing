"""Settings of a dubbing job."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ..jobspec import OutputCodec


class DubInput(BaseModel):
    file: str
    track: int = Field(description="Audio track id (as Media tools shows it)")


class DubRange(BaseModel):
    """Dub only part of the film (to try settings on a laptop before running a whole film)."""

    start_s: float = 0.0
    end_s: float | None = None


class DubModels(BaseModel):
    asr: Literal["small", "medium", "large-v3-turbo", "large-v3"] = "large-v3-turbo"
    translation: Literal["indictrans2-dist", "indictrans2-1b"] = "indictrans2-dist"
    tts: Literal["indicf5"] = "indicf5"
    separation: Literal["mdx-voc-ft", "bs-roformer"] = "mdx-voc-ft"


class DubFit(BaseModel):
    """How a Telugu line may be fitted into the original line's time."""

    max_speedup: float = Field(1.25, ge=1.0, le=1.6, description="Fastest the Telugu line may be played")
    max_slowdown: float = Field(0.85, ge=0.6, le=1.0, description="Slowest the Telugu line may be played")
    overflow_s: float = Field(0.4, ge=0.0, le=2.0, description="May run on into the following silence by this much")


class DubOutput(BaseModel):
    codec: OutputCodec = "flac"
    bitrate_kbps: int | None = None
    mux_into: str | None = Field(default=None, description="Video/MKV to add the Telugu track to (new file)")
    keep_original_audio: bool = False
    output_dir: str | None = None
    track_name: str | None = None
    keep_stems: bool = True


class DubSpec(BaseModel):
    input: DubInput
    source_language: Literal["auto", "en", "hi"] = "auto"
    target_language: Literal["te"] = "te"
    mode: Literal["auto", "review"] = Field("review", description="review: stop after translation to edit lines")
    voices: Literal["clone"] = "clone"
    range: DubRange | None = None
    models: DubModels = DubModels()
    fit: DubFit = DubFit()
    dialogue_channels: Literal["auto", "centre", "all_front"] = Field(
        "auto", description="Where to look for dialogue: auto = centre for 5.1/7.1, left+right for stereo")
    output: DubOutput = DubOutput()
    keep_working_files: bool = False

    @model_validator(mode="after")
    def _check(self) -> DubSpec:
        if self.range and self.range.end_s is not None and self.range.end_s <= self.range.start_s:
            raise ValueError("The end of the range must be after its start")
        return self
