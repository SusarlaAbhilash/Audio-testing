import json
import shutil

import pytest

from fusion_engine.mkvtools import MuxSpec, MuxTrack, extract_tracks, inspect, mux
from fusion_engine.tools import run

pytestmark = pytest.mark.skipif(not shutil.which("mkvmerge"), reason="MKVToolNix not installed")


def test_inspect_lists_tracks(test_set):
    info = inspect(test_set / "movie_tamil.mkv")
    kinds = [t.type for t in info.tracks]
    assert kinds == ["video", "audio"]
    audio = info.audio()[0]
    assert audio.channels == 8 and audio.codec == "FLAC" and audio.language == "tam"


def test_extract_is_bit_exact_and_keeps_metadata(test_set, tmp_path):
    recs = extract_tracks(test_set / "movie_hindi.mkv", [1], tmp_path)
    out = recs[0]["file"]
    assert out.endswith(".eac3")
    meta = json.loads(open(out + ".fusion.json").read())
    assert meta["language"] == "hin"
    # Same packets as inside the MKV (hash the compressed stream, not decoded audio: decoders
    # differ in whether they trim the codec's start delay, which a raw stream does not carry).
    a = run("ffmpeg", ["-v", "error", "-i", str(test_set / "movie_hindi.mkv"), "-map", "0:a", "-c", "copy",
                       "-f", "md5", "-"]).stdout
    b = run("ffmpeg", ["-v", "error", "-i", out, "-c", "copy", "-f", "md5", "-"]).stdout
    assert a == b


def test_mux_with_delays_and_negative_delay(test_set, tmp_path):
    out = tmp_path / "combined.mkv"
    res = mux(MuxSpec(output=str(out), tracks=[
        MuxTrack(file=str(test_set / "movie_hindi.mkv"), id=0),
        MuxTrack(file=str(test_set / "movie_tamil.mkv"), id=1, language="tam", name="Tamil 7.1", default=True,
                 delay_ms=-200),
        MuxTrack(file=str(test_set / "movie_hindi.mkv"), id=1, default=False, delay_ms=0),
    ]))
    info = inspect(res["output"])
    assert [t.type for t in info.tracks] == ["video", "audio", "audio"]
    tamil = info.tracks[1]
    assert tamil.name == "Tamil 7.1" and tamil.default
    # Negative delay is applied by delaying the other tracks instead (nothing is cut).
    # Compare each audio track's start with the video, before and after.
    hin_src, tam_src = inspect(test_set / "movie_hindi.mkv").tracks, inspect(test_set / "movie_tamil.mkv").tracks
    video = info.tracks[0].delay_ms
    assert info.tracks[2].delay_ms - video == pytest.approx(hin_src[1].delay_ms - hin_src[0].delay_ms, abs=2)
    assert tamil.delay_ms - video == pytest.approx(tam_src[1].delay_ms - tam_src[0].delay_ms - 200, abs=2)


def test_mux_refuses_to_overwrite_an_input(test_set):
    src = str(test_set / "movie_hindi.mkv")
    with pytest.raises(ValueError):
        mux(MuxSpec(output=src, tracks=[MuxTrack(file=src, id=0)]))
