# 离线中文基础语音

由项目编写的上述中文短句通过 eSpeak NG 1.52.0 的 cmn 声音合成；没有使用真人录音、Keep 音频或在线 TTS。复现脚本：scripts/generate-voice.py，manifest.json 列出全部文本。PCM WAV，单声道 11025 Hz / 16 bit。

生成工具来自 https://github.com/espeak-ng/espeak-ng/releases/tag/1.52.0 ，源码归档 SHA256：bb4338102ff3b49a81423da8a1a158b420124b055b60fa76cfb4b18677130a23。
eSpeak NG 工具和声音数据按 GPL-3.0-or-later 分发，工具保留在被 Git 忽略的 .tools 目录，不随小程序包分发。GPL 第 2 节说明，运行程序的输出只有在其内容构成受覆盖作品时才受 GPL 覆盖；这些项目自写文字的合成语音不包含工具代码或第三方录音。工具许可：https://github.com/espeak-ng/espeak-ng/blob/1.52.0/COPYING 。本说明不替项目另行指定整体开源许可。

构建时不需要合成工具或网络，直接复制已生成的 WAV。cmn 声音为机械合成音，真机可听性、系统静音、衣物遮挡与连续播放仍需实测。音量开关遵循系统静音，不申请后台语音保活。
