"""Job specification: everything a fusion job needs, as a typed, validated model."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

Role = Literal["dialogue", "donor", "auto"]
OutputCodec = Literal["match", "flac", "pcm", "truehd", "eac3", "ac3", "stems_714"]
UpmixMode = Literal["reference_guided", "generic"]
Where = Literal["local", "server", "hybrid"]


class InputTrack(BaseModel):
    file: str
    track: int = Field(description="Track ID as shown by the inspect step")
    role: Role = "auto"
    language: str | None = None


class OutputSpec(BaseModel):
    layout: Literal["2.0", "5.1", "7.1", "7.1.4"] = "7.1"
    codec: OutputCodec = "flac"
    bitrate_kbps: int | None = Field(default=None, description="Only for AC-3 / E-AC-3")
    mux_into: str | None = Field(default=None, description="MKV to add the result to (written to a new file)")
    keep_original_audio: bool = Field(default=False, description="Also copy the dialogue film's own audio tracks into the MKV")
    follow_input: int | None = Field(default=None, description="With codec 'match': the input (index) whose format the "
                                                               "result follows; default the dialogue input")
    output_dir: str | None = None
    track_name: str | None = None
    keep_stems: bool = True


class UpmixSpec(BaseModel):
    mode: UpmixMode = "reference_guided"
    fallback: Literal["generic"] = "generic"


class RestorationSpec(BaseModel):
    """Optional AI dialogue restoration. Off by default: the normal flow runs unchanged."""

    enabled: bool = False
    model: Literal["dsp", "audiosr-speech", "resemble-enhance"] = "audiosr-speech"
    strength: float = Field(default=0.5, ge=0.0, le=1.0)
    above_cutoff_only: bool = True
    preview_seconds: float | None = Field(default=None, description="Process only this many seconds (preview)")
    preview_start: float = 0.0


class SeparationSpec(BaseModel):
    """Optional neural centre clean-up. Off by default: the normal flow runs unchanged."""

    enabled: bool = False
    model: Literal["mdx-voc-ft", "bs-roformer"] = "mdx-voc-ft"


class ExecutionSpec(BaseModel):
    where: Where = "local"
    profile: Literal["auto", "laptop_cpu", "local_gpu", "server"] = "auto"
    work_dir: str | None = None
    keep_working_files: bool = Field(default=False, description="Keep the decoded working audio (tens of GB per film)")


class JobSpec(BaseModel):
    inputs: list[InputTrack]
    target_language: str | None = None
    output: OutputSpec = OutputSpec()
    upmix: UpmixSpec = UpmixSpec()
    dialogue_restoration: RestorationSpec = RestorationSpec()
    separation: SeparationSpec = SeparationSpec()
    quality_preset: Literal["fast", "balanced", "best"] = "balanced"
    execution: ExecutionSpec = ExecutionSpec()
    me_source: int | None = Field(default=None, description="Input (index) that supplies the music and effects; "
                                                            "default: the best-scored source")

    @field_validator("inputs")
    @classmethod
    def _at_least_one(cls, v: list[InputTrack]) -> list[InputTrack]:
        if not v:
            raise ValueError("At least one input track is needed")
        dialogue = [t for t in v if t.role == "dialogue"]
        if len(dialogue) > 1:
            raise ValueError("Only one input can have the dialogue role")
        return v

    def dialogue_input(self) -> InputTrack:
        for t in self.inputs:
            if t.role == "dialogue":
                return t
        if self.target_language:
            for t in self.inputs:
                if t.language and t.language.lower() == self.target_language.lower():
                    return t
        return self.inputs[0]
