"""Generate project-authored Chinese prompts with the local eSpeak NG 1.52 tool."""

import array
import json
import subprocess
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / ".tools/espeak/bin/espeak-ng"
OUT = ROOT / "miniprogram/src/assets/voice"
PHRASES = dict(
    zip(
        ["n" + str(i) for i in range(11)],
        ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十"],
    )
)
PHRASES.update(
    hundred="百",
    completed="已完成",
    kilometre="公里",
    pace="本公里配速",
    minute="分",
    second="秒",
    fast="配速持续偏快，请按体感放松。",
    slow="配速持续偏慢，可以自行调整，或休息。",
    gps="定位不稳定，请留意前台定位。",
    near="即将达到本地目标。",
    goal="已达到本地目标。校园结果，以服务端判定为准。",
)
OUT.mkdir(parents=True, exist_ok=True)
for name, phrase in PHRASES.items():
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "source.wav"
        subprocess.run(
            [str(TOOL), "-v", "cmn", "-s", "170", "-w", str(source), phrase], check=True
        )
        with wave.open(str(source), "rb") as wav:
            assert (
                wav.getnchannels() == 1
                and wav.getsampwidth() == 2
                and wav.getframerate() == 22050
            )
            samples = array.array("h", wav.readframes(wav.getnframes()))
        converted = array.array(
            "h",
            ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)),
        )
        with wave.open(str(OUT / (name + ".wav")), "wb") as wav:
            wav.setparams((1, 2, 11025, 0, "NONE", "not compressed"))
            wav.writeframes(converted.tobytes())
(OUT / "manifest.json").write_text(
    json.dumps(
        {
            "generator": "eSpeak NG 1.52.0 / cmn",
            "sample_rate": 11025,
            "phrases": PHRASES,
        },
        ensure_ascii=False,
        indent=2,
    )
    + "\n"
)
print(
    f"Generated {len(PHRASES)} mono Chinese speech assets ({sum(p.stat().st_size for p in OUT.glob('*.wav'))} bytes)."
)
