"""内置 OBS 录像（code/obs_engine.py，录制策略"Evo"的新录法，2026-11-30）。

不用真的 OBS 的：
- 找精简版 OBS 的文件夹；从 OBS 日志里读能用的编码器、N 卡驱动太旧时要哪一版；按顺序挑编码器（AV1 编不了改 H.264、一个都没有）
- 设置文件的锁：一个进程用着时另一个等（等不到也照样往下做）
- 打包（tools/build.py 的 add_obs）：精简版 OBS 放进 Evo\\obs，不带 config；许可证说明写上 OBS 的版本；
  控制接口那个位置是 OBS 原来的 obs-websocket（会监听网络）时不打包；小插件的源码改过了、dist/obs 没重做（指纹对不上、没有指纹）时停下
- Evo 崩了以后：OBS 录到一半的文件转成 MP4（"_未完成"），空文件删掉，这一局正在写的不动
- 编码器的设置照 Evo 自己给 ffmpeg 的（码率、最高 1.5 倍、每 2 秒一个关键帧、B 帧按厂家）
- 设置页的画质、声音翻译成 OBS 的：1080p / 原画面、窗口采集为主显示器采集藏着、只录 Apex / 电脑上所有的声音 / 麦克风（音轨怎么分）
- 写出来的 OBS 设置文件（画布、帧数、编码器、音轨名、录到哪；不放托盘图标）；窗口名里的 # 和 : 转义
- 启动 OBS 的环境变量：代理是不通的（内置 OBS 不联网）、带着控制插件的管道名；Evo 自己的代理设置不带进去
- 控制插件的管道：连不上、连上了一直不回，都在限时内报错，不卡死
- 记录程序：录制策略"Evo"用内置 OBS 录、录像开着时一开始在后台先探编码器、第一次开录后收拾上次没录完的；录制策略 OBS 不受影响
用真的精简版 OBS（dist/obs，tools/obs_lite.py 做的；没有、或者这台电脑没有显卡编码器就跳过）：
- 录整个主显示器 2 秒：MP4 在保存位置的月份文件夹里，H.264 1920×1080 60 帧；.json 写着内置 OBS、编码器、码率、事件时刻；
  全程没有 OBS 的窗口；内置 OBS 不连外网（只试过那个不通的代理）；录完 OBS 关掉，临时文件夹清空，没有崩溃报告
- 录到一半 OBS 没了（崩了、被结束）：问状态时发现，日志说一次，录到的那段照常收（最后两三秒还没写进文件，丢了），不卡住
- 测试麦克风（MicCheck）：先 starting、再 recording（有剩几秒、音量），录完 done、文件里有一条声音

运行：python tests/test_obs_engine.py
"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import match_recording
import obs_engine
import recorder

SAMPLE_LOG = """20:10:47.879: ---------------------------------
20:10:47.879: Available Encoders:
20:10:47.879:   Video Encoders:
20:10:47.879: \t- ffmpeg_svt_av1 (SVT-AV1)
20:10:47.879: \t- h264_texture_amf (AMD HW H.264 (AVC))
20:10:47.879: \t- obs_nvenc_h264_tex (NVIDIA NVENC H.264)
20:10:47.879: \t- obs_x264 (x264)
20:10:47.879:   Audio Encoders:
20:10:47.879: \t- ffmpeg_aac (FFmpeg AAC)
20:10:47.879: ==== Startup complete ===============================================
"""

# 驱动太旧的电脑上探编码器时 OBS 33.0.1 日志里的样子（obs-nvenc.dll 的"[NVENC] Test process failed: %s"，
# 原因是 obs-nvenc-test.exe 回的 reason=outdated_driver；编码器是反馈版 #28 那份 evo.log 里 OBS 列出的）
OLD_DRIVER_LOG = """20:10:47.512: [NVENC] Test process failed: outdated_driver
20:10:47.512: NVENC not supported
20:10:47.513: Failed to initialize module 'obs-nvenc.dll'
20:10:47.879: Available Encoders:
20:10:47.879:   Video Encoders:
20:10:47.879: 	- ffmpeg_svt_av1 (SVT-AV1)
20:10:47.879: 	- ffmpeg_aom_av1 (AOM AV1)
20:10:47.879: 	- obs_x264 (x264)
20:10:47.879:   Audio Encoders:
20:10:47.879: 	- ffmpeg_aac (FFmpeg AAC)
20:10:47.879: ==== Startup complete ===============================================
"""


def unit_checks(tmp):
    out = {}
    rules = recorder.load_rules()
    fake = tmp / "fakeobs"
    (fake / "bin" / "64bit").mkdir(parents=True)
    (fake / "bin" / "64bit" / "obs64.exe").write_bytes(b"")
    out["找精简版 OBS 先看 EVO_OBS_DIR"] = obs_engine.find_dir({"EVO_OBS_DIR": str(fake)}) == fake
    old = ("[obs-nvenc] NVENC version: 13.0 (compiled) / 12.1 (driver)\n"
           "[obs-nvenc] Current driver version does not support this NVENC version, please upgrade your driver")
    out["N 卡驱动太旧：从 OBS 日志里认出来，按它编译用的 NVENC 13.0 换算成要 570 以上；没说太旧是 None"] = (
        obs_engine.nvenc_driver_needed(old) == "570.0" and obs_engine.nvenc_driver_needed(SAMPLE_LOG) is None
        and obs_engine.nvenc_driver_needed("NVENC version: 14.0 (compiled)\nOutdatedDriver") == "新版")
    # 反馈版 #28（GTX 1650 Ti 笔记本，0.7.6 用 ffmpeg 还能录）：探编码器时驱动太旧，N 卡插件的测试程序只回"outdated_driver"，
    # 日志里没有"NVENC version: … (compiled)"那一行，OBS 也不列 N 卡的编码器（他那份 evo.log 里 OBS 列的就是下面这三个）
    outdated = OLD_DRIVER_LOG
    out["探编码器时驱动太旧（测试程序回 outdated_driver）：认出来，按内置 OBS 的 NVENC 13.0 换算成要 570 以上"] = (
        obs_engine.nvenc_driver_needed(outdated) == "570.0" and obs_engine.nvenc_failure(outdated) == "outdated_driver"
        and obs_engine.parse_encoders(outdated) == ["ffmpeg_svt_av1", "ffmpeg_aom_av1", "obs_x264"])
    no_nv = OLD_DRIVER_LOG.replace("outdated_driver", "no_devices")
    out["N 卡插件别的原因（如没有 N 卡 no_devices）：不说驱动太旧，原因照样认出来写日志；测试程序崩了也认得；正常的日志没有原因"] = (
        obs_engine.nvenc_driver_needed(no_nv) is None and obs_engine.nvenc_failure(no_nv) == "no_devices"
        and obs_engine.nvenc_failure("[NVENC] Seems the NVENC test subprocess crashed. Better there than here I guess.")
        == "test_crashed" and obs_engine.nvenc_failure(SAMPLE_LOG) is None)
    found = obs_engine.parse_encoders(SAMPLE_LOG)
    out[f"从 OBS 日志里读能用的视频编码器，音频编码器不算（{found}）"] = found == [
        "ffmpeg_svt_av1", "h264_texture_amf", "obs_nvenc_h264_tex", "obs_x264"]
    out["挑编码器：N 卡优先；只有 A 卡用 A 卡；AV1 编不了改 H.264；只有软件编码的（x264）算没有"] = (
        obs_engine.pick_encoder(rules, "h264", found) == ("h264", "obs_nvenc_h264_tex")
        and obs_engine.pick_encoder(rules, "h264", ["h264_texture_amf", "obs_x264"]) == ("h264", "h264_texture_amf")
        and obs_engine.pick_encoder(rules, "av1", found) == ("h264", "obs_nvenc_h264_tex")
        and obs_engine.pick_encoder(rules, "av1", ["obs_nvenc_av1_tex", "obs_nvenc_h264_tex"]) == ("av1", "obs_nvenc_av1_tex")
        and obs_engine.pick_encoder(rules, "h264", ["obs_x264", "ffmpeg_svt_av1"])[1] is None)
    amd_only = ["h264_texture_amf", "h265_texture_amf", "obs_x264"]  # 反馈版 #102：N 卡驱动太旧，OBS 只列出核显的 AMF
    out["挑编码器跟着 OBS 用的显卡（#102）：OBS 在 N 卡上时不用核显的 AMD、Intel 编码器；OBS 在 A 卡 / Intel 上照用；"
        "N 卡编码器哪种都用；不知道 OBS 用哪块时照旧"] = (
        obs_engine.pick_encoder(rules, "h264", amd_only, "nvenc") == ("h264", None)
        and obs_engine.pick_encoder(rules, "av1", amd_only, "nvenc") == ("av1", None)
        and obs_engine.pick_encoder(rules, "h264", ["obs_qsv11_v2"], "nvenc")[1] is None
        and obs_engine.pick_encoder(rules, "h264", amd_only, "amf") == ("h264", "h264_texture_amf")
        and obs_engine.pick_encoder(rules, "h264", ["obs_qsv11_v2", "h264_texture_amf"], "qsv") == ("h264", "obs_qsv11_v2")
        and obs_engine.pick_encoder(rules, "h264", found, "amf") == ("h264", "obs_nvenc_h264_tex")
        and obs_engine.pick_encoder(rules, "h264", found, "nvenc") == ("h264", "obs_nvenc_h264_tex")
        and obs_engine.pick_encoder(rules, "h264", amd_only, None) == ("h264", "h264_texture_amf")
        and obs_engine.skipped_encoders(amd_only, "nvenc") == ["h264_texture_amf", "h265_texture_amf"]
        and obs_engine.skipped_encoders(amd_only, "amf") == [] and obs_engine.skipped_encoders(amd_only, None) == [])
    old_amd = {"encoders": amd_only, "driver": "570.0", "started": True, "nvenc": "outdated_driver", "retry": False}
    old_amd_text = obs_engine.no_encoder_text(old_amd, "nvenc")
    out[f"#102 那种（N 卡驱动太旧、只有核显 AMF、OBS 在 N 卡上）录不了的原因：说驱动要 570，也说没用核显的 AMF（{old_amd_text}）"] = (
        old_amd_text.startswith("NVIDIA 显卡驱动太旧，内置 OBS 要 570.0 以上") and "没用 h264_texture_amf, h265_texture_amf" in old_amd_text
        and "没用" not in obs_engine.no_encoder_text(old_amd, None))
    nv = obs_engine.encoder_settings(rules, "obs_nvenc_h264_tex", 5600)
    amd = obs_engine.encoder_settings(rules, "h264_texture_amf", 5600)
    intel = obs_engine.encoder_settings(rules, "obs_qsv11_v2", 5600)
    out[f"编码器的设置照 Evo 给 ffmpeg 的：N 卡 VBR preset p4（OBS 33 读 preset 不读 preset2）、前瞻关、AQ 默认关、最高 1.5 倍、"
        f"每 2 秒一个关键帧、B 帧 3；A 卡 B 帧 2；Intel 不开（{nv}）"] = (
        nv["rate_control"] == "VBR" and nv["preset"] == "p4" and nv["preset2"] == "p4" and nv["lookahead"] is False
        and nv["adaptive_quantization"] is False and "psycho_aq" not in nv
        and nv["bitrate"] == 5600 and nv["max_bitrate"] == 8400
        and nv["keyint_sec"] == 2 and nv["bf"] == 3 and amd["bf"] == 2 and amd["preset"] == "balanced" and intel["bf"] == 0)
    aq_by_q = {q: obs_engine.encoder_settings(rules, "obs_nvenc_h264_tex", 5600, quality=q)["adaptive_quantization"]
               for q in ("small", "standard", "high", "best", "custom")}
    out[f"N 卡 adaptive_quantization 按画质预设覆盖：标准/省空间/自定义关，高/很高开（{aq_by_q}）"] = (
        aq_by_q == {"small": False, "standard": False, "high": True, "best": True, "custom": False})
    # 老配置只有 preset2 / psycho_aq（旧插件的键）：兼容映射到 preset / adaptive_quantization；新键优先
    legacy = obs_engine.encoder_settings(
        {"obs_encoder_settings": {"nvenc": {"rate_control": "VBR", "preset2": "p4", "psycho_aq": False}}},
        "obs_nvenc_h264_tex", 5600)
    prefer = obs_engine.encoder_settings(
        {"obs_encoder_settings": {"nvenc": {"preset": "p4", "preset2": "p6", "adaptive_quantization": False, "psycho_aq": True}}},
        "obs_nvenc_h264_tex", 5600)
    out[f"N 卡旧键兼容与新键优先：legacy=({legacy.get('preset')}, {legacy.get('adaptive_quantization')})，"
        f"prefer=({prefer.get('preset')}, {prefer.get('adaptive_quantization')})"] = (
        legacy["preset"] == "p4" and legacy["adaptive_quantization"] is False
        and prefer["preset"] == "p4" and prefer["adaptive_quantization"] is False)
    out["窗口名里的 # 和 : 照 OBS 的规矩换成 #22、#3A"] = (
        obs_engine.window_spec("Apex: #1", "Respawn001", "r5apex_dx12.exe") == "Apex#3A #221:Respawn001:r5apex_dx12.exe")

    window = {"mode": "window", "spec": "Apex Legends:Respawn001:r5apex_dx12.exe", "size": (2560, 1440), "monitor_id": "MON"}
    opts = recorder.Options(size="1080p", fps=60, quality="standard", audio=True, audio_source="game", mic=True, mic_volume=50)
    plan = obs_engine.make_plan(rules, opts, "obs_nvenc_h264_tex", window, tmp / "rec")
    kinds = [(s["kind"], s.get("visible", True), s.get("mixers")) for s in plan["sources"]]
    out[f"1080p、只录 Apex + 麦克风：画布 1920×1080；窗口采集为主、显示器采集藏着；第 1 条混好的，原声各一条（{kinds}）"] = (
        plan["canvas"] == (1920, 1080) and plan["output"] == (1920, 1080) and plan["audio_tracks"] == ["mix", "game", "mic"]
        and plan["tracks"] == 7 and kinds == [("window_capture", True, None), ("monitor_capture", False, None),
                                              ("wasapi_process_output_capture", True, 3), ("wasapi_input_capture", True, 5)]
        and plan["sources"][3]["volume"] == 0.5 and plan["track_names"] == {1: "混音", 2: "游戏", 3: "麦克风"}
        and plan["encoder_settings"]["preset"] == "p4" and plan["encoder_settings"]["lookahead"] is False
        and plan["encoder_settings"]["adaptive_quantization"] is False
        and obs_engine.make_plan(rules, recorder.Options(quality="high"), "obs_nvenc_h264_tex", window, tmp / "rec")["encoder_settings"]["adaptive_quantization"] is True
        and plan["bitrate"] == recorder.bitrate(rules, 1920, 1080, 60, "h264", "standard"))
    native = obs_engine.make_plan(rules, recorder.Options(size="native", audio=True, audio_source="system"), "obs_nvenc_h264_tex",
                                  {**window, "size": (2561, 1441)}, tmp / "rec")
    out["原画面：画布是窗口的大小（凑成双数）；电脑上所有的声音用桌面音频，一条音轨"] = (
        native["canvas"] == (2560, 1440) and native["audio_tracks"] == ["system"] and native["tracks"] == 1
        and [s["kind"] for s in native["sources"]][-1] == "wasapi_output_capture" and native["sources"][-1]["mixers"] == 1)
    # 游戏不是 16:9（反馈版 #6、#23，2026-12-01 用户定的）：画布按这一档的高度、宽度跟着游戏的比例，没有黑边
    shapes = {(2560, 1600): (1728, 1080), (1440, 1080): (1440, 1080), (3440, 1440): (2580, 1080), (1920, 1079): (1920, 1080)}
    got = {s: obs_engine.make_plan(rules, opts, "obs_nvenc_h264_tex", {**window, "size": s}, tmp / "rec")["canvas"] for s in shapes}
    narrow = obs_engine.make_plan(rules, opts, "obs_nvenc_h264_tex", {**window, "size": (1440, 1080)}, tmp / "rec")
    out[f"画布跟着游戏的比例（1080p 档）：16:10 → 1728×1080、4:3 → 1440×1080、21:9 → 2580×1080，差一点点的照旧 1920×1080（{got}）；"
        f"码率按画布算"] = (got == shapes and narrow["bitrate"] == recorder.bitrate(rules, 1440, 1080, 60, "h264", "standard"))
    # 电脑上所有的声音录哪个播放设备（2026-12-02 用户要的：NGENUITY 把语音分到别的设备，默认那个录不到队友）
    picked = obs_engine.make_plan(rules, recorder.Options(audio=True, audio_source="system", audio_device="{dev-headset}"),
                                  "obs_nvenc_h264_tex", window, tmp / "rec")
    dev_of = lambda plan: [s["settings"]["device_id"] for s in plan["sources"] if s["kind"] == "wasapi_output_capture"]
    chosen = recorder.options_from({"recording_audio_device": {"id": "{dev-headset}", "name": "耳机 (HyperX Cloud III)"}}, rules)
    junk = [recorder.options_from({"recording_audio_device": v}, rules).audio_device for v in ("耳机", {"id": 3}, {"name": "x"}, None)]
    out[f"电脑上所有的声音：录设置里选的播放设备（{dev_of(picked)}），没选录默认（{dev_of(native)}）；设置读得对，乱的当没选（{junk}）"] = (
        dev_of(picked) == ["{dev-headset}"] and dev_of(native) == ["default"]
        and (chosen.audio_device, chosen.audio_device_name) == ("{dev-headset}", "耳机 (HyperX Cloud III)") and junk == ["", "", "", ""])
    logs = []
    rec = obs_engine.EmbeddedRecording("ffmpeg.exe", recorder.Options(audio=True, audio_source="system", audio_device="{dev-headset}",
                                                                    audio_device_name="耳机 (HyperX Cloud III)"),
                                       tmp / "rec", log=logs.append, rules=rules, obs_dir=fake)
    real_devices = obs_engine.playback_devices
    try:
        obs_engine.playback_devices = lambda: [{"id": "{dev-headset}", "name": "耳机 (HyperX Cloud III)", "default": False}]
        rec._check_device(rec.options)
        kept = rec.options.audio_device
        obs_engine.playback_devices = lambda: []  # 读不出设备列表：照设置的录
        rec._check_device(rec.options)
        unknown = rec.options.audio_device
        obs_engine.playback_devices = lambda: [{"id": "{dev-spatial}", "name": "NGENUITY - 8 Channel Spatial", "default": True}]
        rec._check_device(rec.options)  # 耳机拔了
    finally:
        obs_engine.playback_devices = real_devices
    out[f"开录时选的播放设备还在：照它录；读不出列表：照设置；没连着（耳机拔了）：这一局录默认，日志说一句（{logs}）"] = (
        kept == "{dev-headset}" and unknown == "{dev-headset}" and rec.options.audio_device == ""
        and len(logs) == 1 and "耳机 (HyperX Cloud III)" in logs[0] and "没连着" in logs[0])
    # 录哪个麦克风（反馈版 #19，2026-12-05：有几个麦克风时，Windows 默认的不一定是玩家说话用的那个）
    mic_of = lambda plan: [s["settings"]["device_id"] for s in plan["sources"] if s["kind"] == "wasapi_input_capture"]
    with_mic = obs_engine.make_plan(rules, recorder.Options(audio=True, mic=True, mic_device="{mic-headset}"),
                                    "obs_nvenc_h264_tex", window, tmp / "rec")
    default_mic = obs_engine.make_plan(rules, recorder.Options(audio=True, mic=True), "obs_nvenc_h264_tex", window, tmp / "rec")
    no_mic = obs_engine.make_plan(rules, recorder.Options(audio=True, mic=False, mic_device="{mic-headset}"),
                                  "obs_nvenc_h264_tex", window, tmp / "rec")
    chosen = recorder.options_from({"recording_mic_device": {"id": "{mic-headset}", "name": "麦克风 (HyperX Cloud III)"}}, rules)
    junk = [recorder.options_from({"recording_mic_device": v}, rules).mic_device for v in ("麦克风", {"id": 3}, {"name": "x"}, None)]
    out[f"麦克风：录设置里选的（{mic_of(with_mic)}），没选录默认（{mic_of(default_mic)}），不录麦克风时没有（{mic_of(no_mic)}）；"
        f"设置读得对、和播放设备分开，乱的当没选（{junk}）"] = (
        mic_of(with_mic) == ["{mic-headset}"] and mic_of(default_mic) == ["default"] and mic_of(no_mic) == []
        and (chosen.mic_device, chosen.mic_device_name) == ("{mic-headset}", "麦克风 (HyperX Cloud III)")
        and chosen.audio_device == "" and junk == ["", "", "", ""])
    out[f"测试麦克风：录选的那个（{mic_of(obs_engine.mic_plan(tmp, '{mic-headset}'))}），没选录默认（{mic_of(obs_engine.mic_plan(tmp))}）"] = (
        mic_of(obs_engine.mic_plan(tmp, "{mic-headset}")) == ["{mic-headset}"] and mic_of(obs_engine.mic_plan(tmp)) == ["default"])
    logs = []
    rec = obs_engine.EmbeddedRecording("ffmpeg.exe", recorder.Options(audio=True, mic=True, mic_device="{mic-headset}",
                                                                    mic_device_name="麦克风 (HyperX Cloud III)"),
                                       tmp / "rec", log=logs.append, rules=rules, obs_dir=fake)
    real_mics, real_devices = obs_engine.microphones, obs_engine.playback_devices
    try:
        obs_engine.playback_devices = lambda: (_ for _ in ()).throw(AssertionError("没选播放设备，不该去读"))
        obs_engine.microphones = lambda: [{"id": "{mic-headset}", "name": "麦克风 (HyperX Cloud III)", "default": False}]
        rec._check_device(rec.options)
        kept = rec.options.mic_device
        obs_engine.microphones = lambda: []  # 读不出设备列表：照设置的录
        rec._check_device(rec.options)
        unknown = rec.options.mic_device
        obs_engine.microphones = lambda: [{"id": "{mic-ngenuity}", "name": "NGENUITY - Microphone", "default": True}]
        rec._check_device(rec.options)  # 耳机拔了
    finally:
        obs_engine.microphones, obs_engine.playback_devices = real_mics, real_devices
    out[f"开录时选的麦克风还在：照它录；读不出列表：照设置；没连着（耳机拔了）：这一局录默认，日志说一句（{logs}）"] = (
        kept == "{mic-headset}" and unknown == "{mic-headset}" and rec.options.mic_device == ""
        and len(logs) == 1 and "麦克风 (HyperX Cloud III)" in logs[0] and "没连着" in logs[0])
    found = obs_engine.microphones()
    out[f"读得出这台电脑的麦克风列表（{len(found)} 个，最多一个是默认，每个都有 ID 和名字）"] = (
        isinstance(found, list) and sum(1 for d in found if d["default"]) <= 1
        and all(d["id"] and d["name"] for d in found))
    silent = obs_engine.make_plan(rules, recorder.Options(audio=False), "obs_nvenc_h264_tex",
                                  {"mode": "monitor", "spec": None, "size": (1920, 1200), "monitor_id": "MON"}, tmp / "rec")
    out["不录声音、录整个屏幕：只有显示器采集（亮着），没有声音源"] = (
        [s["kind"] for s in silent["sources"]] == ["monitor_capture"] and silent["sources"][0].get("visible", True)
        and silent["audio_tracks"] == [] and silent["tracks"] == 1)

    obs_engine.write_config(fake, {**plan, "adapter": 2})
    with_gpu = (obs_engine.config_dir(fake) / "user.ini").read_text(encoding="utf-8")
    found = [(0, "核显", [111]), (1, "N 卡", [222, 333])]
    out["用哪块显卡（#4、#10）：找接着游戏那块显示器的显卡，写进 user.ini 的 [Video] AdapterIdx；找不到不写（让 OBS 自己定）"] = (
        obs_engine.adapter_for(333, found) == (1, "N 卡") and obs_engine.adapter_for(999, found) == (None, None)
        and obs_engine.adapter_for(None, found) == (None, None) and "[Video]\nAdapterIdx=2" in with_gpu)
    found = [(0, "AMD 610M", [111], 0x1002), (1, "RTX 4070", [222], 0x10DE), (2, "Arc", [333], 0x8086),
             (3, "Microsoft Basic Render Driver", [], 0x1414)]
    out["显卡的厂家（#102）：DXGI 的厂家编号换成这家的编码器 N 卡 nvenc / AMD amf / Intel qsv，认不出、找不到是 None"] = (
        obs_engine.gpu_for(222, found) == (1, "RTX 4070", "nvenc") and obs_engine.gpu_for(111, found)[2] == "amf"
        and obs_engine.gpu_for(333, found)[2] == "qsv" and obs_engine.gpu_for(999, found) == (None, None, None)
        and obs_engine.gpu_for(None, found) == (None, None, None) and obs_engine.adapter_for(222, found) == (1, "RTX 4070"))
    obs_engine.write_config(fake, plan)
    conf = obs_engine.config_dir(fake)
    ini = (conf / "basic" / "profiles" / "Evo" / "basic.ini").read_text(encoding="utf-8")
    enc = json.loads((conf / "basic" / "profiles" / "Evo" / "recordEncoder.json").read_text(encoding="utf-8"))
    scene = json.loads((conf / "basic" / "scenes" / "Evo.json").read_text(encoding="utf-8"))
    items = scene["sources"][-1]["settings"]["items"]
    user = (conf / "user.ini").read_text(encoding="utf-8")
    rec_dir = str(tmp / "rec").replace("\\", "\\\\")
    out["写出来的 OBS 设置：画布和输出、60 帧、编码器、录到哪（混合 MP4）、三条音轨的名字；画面等比放进画布；不放托盘图标、不弹向导"] = (
        "BaseCX=1920" in ini and "OutputCY=1080" in ini and "FPSInt=60" in ini and "RecEncoder=obs_nvenc_h264_tex" in ini
        and f"RecFilePath={rec_dir}" in ini and "RecFormat2=hybrid_mp4" in ini and "RecTracks=7" in ini
        and "Track3Name=麦克风" in ini and enc["bf"] == 3 and items[0]["bounds_type"] == 2 and items[0]["bounds"] == {"x": 1920.0, "y": 1080.0}
        and items[1]["visible"] is False and "SysTrayEnabled=false" in user and "FirstRun=true" in user and "AdapterIdx" not in user
        and not (conf / "plugin_config" / "obs-websocket").exists())

    plan120 = obs_engine.make_plan(rules, recorder.Options(size="1080p", fps=120, quality="standard", audio=False),
                                   "obs_nvenc_h264_tex", {"mode": "monitor", "spec": None, "size": (1920, 1080), "monitor_id": "M"}, tmp / "rec")
    obs_engine.write_config(fake, plan120)
    ini120 = (conf / "basic" / "profiles" / "Evo" / "basic.ini").read_text(encoding="utf-8")
    out["120 帧选项：内置 OBS 写出 FPSType=1 和 FPSInt=120，码率按 120 帧算"] = (
        "FPSType=1" in ini120 and "FPSInt=120" in ini120 and plan120["bitrate"] == plan["bitrate"] * 2)

    env = obs_engine.launch_env("evo-obs-test", {"PATH": "x", "HTTPS_PROXY": "http://corp:8080", "EVO_OBS_PIPE": "old"})
    out[f"启动 OBS 的环境变量：代理换成不通的（内置 OBS 不联网），玩家自己的代理不带进去，带着这次的管道名"] = (
        env["https_proxy"] == env["http_proxy"] == env["all_proxy"] == obs_engine.NO_NETWORK_PROXY
        and "HTTPS_PROXY" not in env and env["EVO_OBS_PIPE"] == "evo-obs-test" and env["PATH"] == "x"
        and "EVO_OBS_PIPE" not in obs_engine.launch_env(None, {"EVO_OBS_PIPE": "old"}))
    game = obs_engine.launch_env("p", {"EVO_OBS_GAME_WINDOW": "1"}, game_window=0x1A2B)
    out["启动 OBS 时把游戏窗口告诉控制插件（前台被拿走时 OBS 自己还给它）；没有游戏窗口就不带，旧的不带进去"] = (
        game["EVO_OBS_GAME_WINDOW"] == str(0x1A2B)
        and "EVO_OBS_GAME_WINDOW" not in obs_engine.launch_env("p", {"EVO_OBS_GAME_WINDOW": "1"}))
    said = [obs_engine.focus_text(s) for s in (
        {"fg_taken": 0}, {"fg_taken": 1, "fg_returned": 1}, {"fg_taken": 2, "fg_returned": 1, "fg_failed": 3},
        {"fg_taken": 1, "fg_failed": 4}, {})]
    out[f"日志：控制插件说前台被 OBS 拿走了才写，写清楚还回去没有（{said}）"] = (
        said[0] is None and said[4] is None and "还给了游戏（1 次）" in said[1] and "拿走了前台（1 次）" in said[1]
        and "还给了游戏 1 次，还有 3 次没还成" in said[2] and "没还成（4 次）" in said[3])
    return out


def silent_pipe(name, stop):
    """一个只接受连接、从不回答的命名管道（模拟 OBS 卡住）。"""
    k32 = ctypes.windll.kernel32
    k32.CreateNamedPipeW.restype = wt.HANDLE
    handle = k32.CreateNamedPipeW(rf"\\.\pipe\{name}", 3, 0, 1, 4096, 4096, 0, None)

    def run():
        k32.ConnectNamedPipe(handle, None)
        stop.wait(10)
        k32.CloseHandle(handle)
    threading.Thread(target=run, daemon=True).start()


def pipe_checks():
    out = {}
    t0 = time.monotonic()
    try:
        obs_engine.pipe_request("evo-obs-nobody-here", "status", timeout=0.5)
        nobody = "回答了"
    except obs_engine.PipeError as e:
        nobody = str(e)
    took1 = time.monotonic() - t0
    stop = threading.Event()
    silent_pipe("evo-obs-test-silent", stop)
    time.sleep(0.2)
    t0 = time.monotonic()
    try:
        obs_engine.pipe_request("evo-obs-test-silent", "status", timeout=1)
        hung = "回答了"
    except obs_engine.PipeError as e:
        hung = str(e)
    took2 = time.monotonic() - t0
    stop.set()
    out[f"控制插件的管道：没人开着（{nobody}，{took1:.1f} 秒）、连上了一直不回（{hung}，{took2:.1f} 秒）都在限时内报错，不卡死"] = (
        "连不上" in nobody and took1 < 1.5 and "没有回答" in hung and took2 < 2.5)
    return out


class FakeEngineRec:
    made = []

    def __init__(self, ffmpeg, options, out_dir, log=print, rules=None):
        self.out_dir, self.events, self.hud_changes = out_dir, [], []
        FakeEngineRec.made.append(self)

    def start(self, pid):
        pass


# 反馈版 #71 那台电脑（RTX 4060 Ti）在 Apex 刚启动时探编码器的 OBS 日志：N 卡插件的检测程序 2.5 秒超时，不写原因
TIMEOUT_LOG = OLD_DRIVER_LOG.replace("outdated_driver", "unknown")


def probe_checks(tmp):
    """探编码器（obs_engine.probe）：结果靠不住（N 卡插件检测超时）时不记住、要用时再探，最多 PROBE_TRIES 次；
    确定的结果（探到了、驱动太旧）记住，不再启动 OBS。用假的 launch：每启动一次写一份 OBS 日志。"""
    out = {}
    real = (obs_engine.launch, obs_engine.quit_obs, obs_engine.write_config)
    real_gpu_for = obs_engine.gpu_for
    launched = []

    def run(name, texts, calls, fresh=False):
        """在一个新的 OBS 文件夹里探 calls 次（每次启动 OBS 依次写 texts 里的日志），返回 (每次的结果, 日志, 启动了几次)。"""
        obs_dir = tmp / f"probe_{name}"
        logs_dir = obs_engine.config_dir(obs_dir) / "logs"
        queue, lines, start = list(texts), [], len(launched)

        def fake_launch(folder, pipe=None, game_window=None):
            logs_dir.mkdir(parents=True, exist_ok=True)
            n = len(launched)
            launched.append(n)
            (logs_dir / f"2026-12-02 13-59-{n:02d}.txt").write_text(queue.pop(0) if queue else texts[-1], encoding="utf-8")
            return SimpleNamespace(poll=lambda: None, pid=0)

        obs_engine.launch, obs_engine.quit_obs = fake_launch, lambda proc, wait=None: None
        obs_engine.write_config = lambda folder, plan: None
        results = [obs_engine.probe(obs_dir, log=lines.append, timeout=5, fresh=fresh) for _ in range(calls)]
        return results, lines, len(launched) - start

    try:
        got, lines, n = run("timeout_then_ok", [TIMEOUT_LOG, SAMPLE_LOG], 3)
        text = "\n".join(lines)
        out[f"探编码器：第一次 N 卡检测超时（只有 x264）不记住、说开局时再探，第二次探到 N 卡就记住，第三次不再启动 OBS"
            f"（启动 {n} 次；{lines}）"] = (
            n == 2 and got[0]["retry"] and got[0]["nvenc"] == "unknown" and "obs_nvenc_h264_tex" not in got[0]["encoders"]
            and "检测程序超时了" in text and "开局时再探一次" in text
            and "obs_nvenc_h264_tex" in got[1]["encoders"] and not got[1]["retry"] and got[2] is got[1]
            and "又探了一次编码器（第 2 次）" in text)

        got, lines, n = run("always_timeout", [TIMEOUT_LOG], 5)
        out[f"探编码器：一直超时时一次记录最多探 {obs_engine.PROBE_TRIES} 次，之后照最后一次的记住、不再启动 OBS（启动 {n} 次）"] = (
            n == obs_engine.PROBE_TRIES and [r["retry"] for r in got[:3]] == [True, True, False] and got[4] is got[2]
            and any(f"已经探了 {obs_engine.PROBE_TRIES} 次" in line for line in lines))

        got, lines, n = run("old_driver", [OLD_DRIVER_LOG], 3)
        old_text = obs_engine.no_encoder_text(got[0])
        out[f"探编码器：驱动太旧是确定的，探一次就记住（启动 {n} 次）；录不了的原因写驱动要 570、N 卡插件的原因，不说再探（{old_text}）"] = (
            n == 1 and not got[0]["retry"] and not obs_engine.unsure(got[0]) and "570.0" in old_text
            and "N 卡插件：outdated_driver" in old_text and "再探" not in old_text)

        got, lines, n = run("fresh", [TIMEOUT_LOG], 2, fresh=True)
        out[f"探编码器：设置页重新检测（fresh）每次都探（启动 {n} 次），不说开局时再探（日志它自己写）"] = (
            n == 2 and not any("开局时再探" in line for line in lines))

        timeout_result = run("unsure_text", [TIMEOUT_LOG], 1)[0][0]
        unsure_text = obs_engine.no_encoder_text(timeout_result)
        out[f"录不了的原因：检测超时时写上 N 卡插件的原因和下一局再探（{unsure_text}）"] = (
            "N 卡插件：unknown，检测程序超时了" in unsure_text and unsure_text.endswith("下一局开局时再探一次")
            and "obs_x264" in unsure_text)
        out["结果靠不住的判断：探到显卡编码器的不算；OBS 没启动好、N 卡检测超时 / 崩了算；没有 N 卡、驱动太旧不算"] = (
            not obs_engine.unsure({"encoders": ["obs_nvenc_h264_tex"], "started": True, "nvenc": "unknown"})
            and obs_engine.unsure({"encoders": [], "started": False, "nvenc": None})
            and obs_engine.unsure({"encoders": ["obs_x264"], "started": True, "nvenc": "test_crashed"})
            and not obs_engine.unsure({"encoders": ["obs_x264"], "started": True, "nvenc": "no_devices"})
            and not obs_engine.unsure({"encoders": ["obs_x264"], "started": True, "nvenc": "outdated_driver"}))
        out["结果靠不住的判断（#102 以后）：N 卡检测超时、只探到核显的 AMF 也算靠不住（OBS 在 N 卡上时核显的不用）；"
            "驱动太旧、只有 AMF 是确定的；A 卡电脑（没有 N 卡）只有 AMF 不算"] = (
            obs_engine.unsure({"encoders": ["h264_texture_amf", "obs_x264"], "started": True, "nvenc": "unknown"})
            and not obs_engine.unsure({"encoders": ["h264_texture_amf"], "started": True, "nvenc": "outdated_driver"})
            and not obs_engine.unsure({"encoders": ["h264_texture_amf"], "started": True, "nvenc": "no_devices"})
            and not obs_engine.unsure({"encoders": ["h264_texture_amf"], "started": True, "nvenc": None}))

        rec_dir = tmp / "probe_start_rec"
        run("start", [TIMEOUT_LOG], 0)  # 只为装好假的 launch（写到 probe_start 的日志文件夹）
        rec = obs_engine.EmbeddedRecording("ffmpeg.exe", match_recording.options_from({}), rec_dir, log=lambda s: None,
                                           obs_dir=tmp / "probe_start")
        try:
            rec.start()
            why = "没报错"
        except recorder.RecordingUnavailable as e:
            why = str(e)
        out[f"开录时探到的只有 x264（N 卡检测超时）：录不了，原因里写着 N 卡插件超时、下一局再探（{why}）"] = (
            "N 卡插件：unknown" in why and "下一局开局时再探一次" in why)

        amd_log = OLD_DRIVER_LOG.replace("\t- obs_x264 (x264)", "\t- h264_texture_amf (AMD HW H.264 (AVC))\n"
                                         "20:10:47.879: \t- h265_texture_amf (AMD HW H.265 (HEVC))\n20:10:47.879: \t- obs_x264 (x264)")
        why = {}
        for gpu in ("nvenc", "amf"):
            run(f"start_102_{gpu}", [amd_log], 0)
            obs_engine.gpu_for = lambda monitor, found=None, gpu=gpu: (0, "显卡", gpu)
            rec = obs_engine.EmbeddedRecording("ffmpeg.exe", match_recording.options_from({}), tmp / f"rec_102_{gpu}",
                                               log=lambda s: None, obs_dir=tmp / f"probe_start_102_{gpu}")
            rec._check_device = lambda opts: (_ for _ in ()).throw(  # 挑好编码器后的下一步：到这里就停，不启动 OBS
                recorder.RecordingUnavailable("到这里就算挑好了编码器"))
            try:
                rec.start()
                why[gpu] = "没报错"
            except recorder.RecordingUnavailable as e:
                why[gpu] = str(e)
            finally:
                obs_engine.gpu_for = real_gpu_for
        out[f"开录（#102）：N 卡驱动太旧、只有核显 AMF，OBS 在 N 卡上 → 录不了，说驱动要 570、没用 AMF（{why['nvenc']}）；"
            f"OBS 就在 A 卡上 → 用 AMF 往下录（{why['amf']}）"] = (
            "驱动太旧，内置 OBS 要 570.0 以上" in why["nvenc"] and "没用 h264_texture_amf" in why["nvenc"]
            and why["amf"] == "到这里就算挑好了编码器")
    finally:
        obs_engine.launch, obs_engine.quit_obs, obs_engine.write_config = real
        obs_engine.gpu_for = real_gpu_for
    return out


IGPU, DGPU = ("AMD Radeon(TM) Graphics", "1002:1638"), ("NVIDIA GeForce GTX 1650", "10de:1f9d")
LOW, HIGH = 85099, 72253  # 两块显卡的 LUID（编的）：「节能」是核显，「高性能」是 N 卡
# Evo 这个进程里 DXGI 列出来的（adapters 的样子）：屏幕（HMONITOR 111）接在核显上
ADAPTERS = [(0, IGPU[0], [111], 0x1002, LOW, 0x1638), (1, DGPU[0], [], 0x10DE, HIGH, 0x1F9D)]
TEST_GPU_KEY = r"Software\Evo-test-gpu-obs"  # 图形设置写在测试用的位置，跑完删掉


def adapter_log(first, second, loaded=0):
    """像内置 OBS 33 启动时写的显卡那几行（照反馈版 #117 那份的格式：显示器都列在第 0 块下面），后面接上编码器列表。
    first、second = (名字, PCI ID)，按 OBS 列的顺序；loaded：用的编号。"""
    lines = ["12:00:00.000: Initializing D3D11...", "12:00:00.000: Available Video Adapters: "]
    for i, (name, pci) in enumerate((first, second)):
        lines += [f"12:00:00.001: \tAdapter {i}: {name}", "12:00:00.001: \t  Dedicated VRAM: 4129292288 (3.8 GiB)",
                  f"12:00:00.001: \t  PCI ID:         {pci}"]
        if i == 0:
            lines += ["12:00:00.001: \t  output 0:", "12:00:00.001: \t    name=显示器", "12:00:00.001: \t  output 1:"]
    lines.append(f"12:00:00.002: Loading up D3D11 on adapter {(first, second)[loaded][0]} ({loaded})")
    return "\n".join(lines) + "\n" + SAMPLE_LOG


def remove_gpu_key():
    import winreg

    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, TEST_GPU_KEY)
    except FileNotFoundError:
        pass


def adapter_checks(tmp):
    """内置 OBS 跑错显卡（反馈版 #117、#137，2026-12-05 方案 A）：读 OBS 日志里用的哪块、和接屏幕的那块比，对不上时在
    Windows 图形设置里给 obs64.exe 选接屏幕的那块、再启动一次；之后照这个设置，不写 AdapterIdx、先用那块显卡的编码器。
    用假的 OBS（每启动一次写一份日志：图形设置是「节能」时用核显，不然用 N 卡）、假的控制插件。"""
    import capture

    out = {}
    screen = obs_engine.gpu_by_luid(LOW, ADAPTERS)
    wrong, right = adapter_log(DGPU, IGPU), adapter_log(IGPU, DGPU)
    out[f"OBS 日志里用的显卡：编号、名字、PCI ID（{obs_engine.loaded_adapter(wrong)}）；还没写到那一行是 None"] = (
        obs_engine.loaded_adapter(wrong) == {"index": 0, "name": DGPU[0], "pci": DGPU[1]}
        and obs_engine.loaded_adapter(adapter_log(DGPU, IGPU, 1))["pci"] == IGPU[1]
        and obs_engine.loaded_adapter(SAMPLE_LOG) is None and obs_engine.loaded_adapter("") is None)
    out[f"接屏幕的显卡按 LUID 找（{screen}），PCI ID 写法和 OBS 日志一样；找不到是 None"] = (
        screen == {"luid": LOW, "name": IGPU[0], "vendor": 0x1002, "pci": IGPU[1]}
        and obs_engine.gpu_by_luid(12345, ADAPTERS) is None and obs_engine.gpu_by_luid(None, ADAPTERS) is None)
    out["是不是同一块：有 PCI ID 比 PCI ID（名字一样也不算），没有比名字"] = (
        obs_engine.same_gpu({"name": IGPU[0], "pci": IGPU[1]}, screen)
        and not obs_engine.same_gpu({"name": IGPU[0], "pci": DGPU[1]}, screen)
        and obs_engine.same_gpu({"name": IGPU[0], "pci": None}, screen)
        and not obs_engine.same_gpu({"name": DGPU[0], "pci": None}, screen))
    out["图形设置选哪项：屏幕接在「节能」那块选 1、「高性能」那块选 2；只有一块显卡、都不是、查不出来不选"] = (
        obs_engine.wanted_preference(LOW, LOW, HIGH) == "1" and obs_engine.wanted_preference(HIGH, LOW, HIGH) == "2"
        and obs_engine.wanted_preference(LOW, LOW, LOW) is None and obs_engine.wanted_preference(7, LOW, HIGH) is None
        and obs_engine.wanted_preference(None, LOW, HIGH) is None and obs_engine.wanted_preference(LOW, None, None) is None)
    used_wrong, used_right = obs_engine.loaded_adapter(wrong), obs_engine.loaded_adapter(right)
    verdicts = {
        "对得上": obs_engine.adapter_check(used_right, screen, LOW, HIGH, None),
        "OBS 在 N 卡上": obs_engine.adapter_check(used_wrong, screen, LOW, HIGH, None),
        "选过节能还不对": obs_engine.adapter_check(used_wrong, screen, LOW, HIGH, "1"),
        "只有一块能选": obs_engine.adapter_check(used_wrong, screen, LOW, LOW, None),
        "日志里没写": obs_engine.adapter_check(obs_engine.loaded_adapter(SAMPLE_LOG), screen, LOW, HIGH, None),
        "查不出屏幕": obs_engine.adapter_check(used_wrong, None, LOW, HIGH, None),
    }
    out[f"开录前的检查：对得上、看不出来什么都不做；OBS 在没接屏幕的 N 卡上 → 选「节能」再启动；选过了还不对、"
        f"只有一块能选 → 换不了（{verdicts}）"] = (
        verdicts["对得上"][0] == "ok" and verdicts["OBS 在 N 卡上"] == ("switch", "1", DGPU[0])
        and verdicts["选过节能还不对"] == ("stuck", "1", DGPU[0]) and verdicts["只有一块能选"] == ("stuck", None, DGPU[0])
        and verdicts["日志里没写"][0] == "ok" and verdicts["查不出屏幕"][0] == "ok")
    rules = recorder.load_rules()
    both = ["obs_nvenc_h264_tex", "h264_texture_amf", "obs_qsv11_v2"]
    out["挑编码器：prefer 那家排到最前（OBS 照图形设置跑在 A 卡核显上先用 AMF），不给照 config 的顺序（N 卡先）"] = (
        obs_engine.pick_encoder(rules, "h264", both, "amf", "amf") == ("h264", "h264_texture_amf")
        and obs_engine.pick_encoder(rules, "h264", both, "amf") == ("h264", "obs_nvenc_h264_tex")
        and obs_engine.pick_encoder(rules, "h264", ["obs_nvenc_h264_tex"], "amf", "amf") == ("h264", "obs_nvenc_h264_tex")
        and obs_engine.pick_encoder(rules, "h264", both, "nvenc", "nvenc") == ("h264", "obs_nvenc_h264_tex"))

    real = {name: getattr(obs_engine, name) for name in (
        "probe", "adapters", "gpu_luids", "screen_luid", "monitor_of", "primary_monitor", "monitor_device", "launch",
        "quit_obs", "calm_obs_windows", "window_info", "find_dir")}
    real_rec = (recorder.find_window, recorder.window_capture_has_border)
    real_key = capture.GPU_PREFS_KEY
    capture.GPU_PREFS_KEY = TEST_GPU_KEY
    remove_gpu_key()
    found = {"encoders": both, "started": True, "nvenc": None, "driver": None, "retry": False}
    launched, quits = [], []

    def record(name, obs_dir, source="desktop", screen_luid=LOW):
        """在 obs_dir 里用假的 OBS 录一局（只到开始录），返回 (rec, 日志, 这一局启动了几次 OBS)。"""
        logs_dir = obs_engine.config_dir(obs_dir) / "logs"
        start = len(launched)

        def fake_launch(folder, pipe=None, game_window=None):
            logs_dir.mkdir(parents=True, exist_ok=True)
            conf = obs_engine.config_dir(folder)
            user = (conf / "user.ini").read_text(encoding="utf-8")
            ini = (conf / "basic" / "profiles" / "Evo" / "basic.ini").read_text(encoding="utf-8")
            n = len(launched)
            launched.append({"adapter_idx": "AdapterIdx" in user, "encoder": re.search(r"RecEncoder=(\S+)", ini).group(1),
                             "started": False})
            on_igpu = obs_engine.obs_preference(folder) == "1"
            (logs_dir / f"2026-12-05 12-00-{n:02d}.txt").write_text(
                adapter_log(IGPU, DGPU) if on_igpu else adapter_log(DGPU, IGPU), encoding="utf-8")
            return SimpleNamespace(poll=lambda: None, pid=0)

        def fake_ask(command, timeout=2.0):
            me = launched[-1]
            if command.startswith("size "):  # 窗口采集出画面了
                return {"width": 1920, "height": 1080}
            if command == "start":
                me["started"] = True
                return {"ok": True}
            return {"ready": True, "active": True, "started_at": time.time()} if me["started"] else {"ready": True}

        obs_engine.launch = fake_launch
        obs_engine.screen_luid = screen_luid if callable(screen_luid) else lambda monitor: screen_luid
        lines = []
        rec = obs_engine.EmbeddedRecording("ffmpeg.exe", recorder.Options(source=source, audio=False), tmp / f"rec_{name}",
                                           log=lines.append, rules=rules, obs_dir=obs_dir,
                                           find_pid_name=lambda pid: "r5apex_dx12.exe")
        rec._ask = fake_ask
        rec.start()
        return rec, lines, len(launched) - start

    try:
        obs_engine.probe = lambda *a, **k: found
        obs_engine.adapters = lambda: ADAPTERS
        obs_engine.gpu_luids = lambda: (LOW, HIGH)
        obs_engine.monitor_of = lambda hwnd=None: 111
        obs_engine.primary_monitor = lambda: ("MON", 1920, 1080)
        obs_engine.monitor_device = lambda hmonitor: ("MON", 1920, 1080) if hmonitor == 111 else (None, None, None)
        obs_engine.quit_obs = lambda proc, wait=None: quits.append(len(launched))
        obs_engine.calm_obs_windows = lambda *a, **k: {}
        obs_dir = tmp / "obs_wrong_gpu"
        rec, lines, n = record("switch", obs_dir)
        first, second = launched[-2:] if n == 2 else (launched[-1], {})
        text = "\n".join(lines)
        out[f"OBS 跑在没接屏幕的 N 卡上（录整个屏幕）：没开始录就关掉，obs64.exe 设成「节能」，再启动一次（启动 {n} 次，"
            f"第一次{'没' if not first['started'] else ''}开始录）；日志说了为什么、改了什么（{[l for l in lines if '显卡' in l][:1]}）"] = (
            n == 2 and not first["started"] and second.get("started") and quits == [1]
            and obs_engine.obs_preference(obs_dir) == "1" and "不是接着屏幕的那块" in text
            and "obs64.exe 设成「节能」（原来是没设过" in text and "重新启动它" in text)
        out[f"再启动的那次：不写 AdapterIdx（第一次写了：{first['adapter_idx']}），先用核显自己的编码器（{first['encoder']} → "
            f"{second.get('encoder')}），开录日志里的显卡是核显（{rec.gpu}）"] = (
            first["adapter_idx"] and not second.get("adapter_idx") and first["encoder"] == "obs_nvenc_h264_tex"
            and second.get("encoder") == "h264_texture_amf" and rec.encoder == "h264_texture_amf" and rec.gpu == IGPU[0]
            and any(f"显卡 {IGPU[0]}" in l for l in lines))

        rec, lines, n = record("again", obs_dir)
        out[f"下一局：照着图形设置，OBS 一启动就在核显上，只启动一次、不写 AdapterIdx、用 AMF，不再说换显卡（启动 {n} 次）"] = (
            n == 1 and not launched[-1]["adapter_idx"] and launched[-1]["encoder"] == "h264_texture_amf"
            and not any("不是接着屏幕" in l for l in lines))

        rec, lines, n = record("external", obs_dir, screen_luid=HIGH)  # 屏幕其实接在 N 卡上（外接显示器）：要选「高性能」
        out[f"图形设置选错了（屏幕接在 N 卡上）：改成「高性能」再启动一次（启动 {n} 次，现在 {obs_engine.obs_preference(obs_dir)}）"] = (
            n == 2 and obs_engine.obs_preference(obs_dir) == "2" and any("设成「高性能」（原来是节能" in l for l in lines))

        def boom(monitor):
            raise ctypes.ArgumentError("某台电脑上想不到的错")

        rec, lines, n = record("boom", tmp / "obs_boom", screen_luid=boom)
        said = [l for l in lines if "检查内置 OBS 用的显卡时出错" in l]
        out[f"兜底：检查显卡时出了想不到的错，当作对得上、照常录，日志说一句（启动 {n} 次，{said}）"] = (
            n == 1 and launched[-1]["started"] and len(said) == 1 and "照常录" in said[0]
            and obs_engine.obs_preference(tmp / "obs_boom") is None)
        capture.set_preference(obs_engine.exe_path(tmp / "obs_boom"), "1")
        obs_engine.gpu_luids = lambda: (_ for _ in ()).throw(ctypes.ArgumentError("又一个想不到的错"))
        fallback = obs_engine.obs_gpu(tmp / "obs_boom", 111, ADAPTERS)
        obs_engine.gpu_luids = lambda: (LOW, HIGH)
        out[f"兜底：查图形设置选的哪块显卡出错时，照以前的做法找接屏幕的那块（{fallback}）"] = (
            fallback == {"adapter": 0, "gpu": "amf", "prefer": None})

        # 查显卡分三步、不堆在一起（2026-12-05 用户定的）。①：看到 Apex 启动时只问 Windows，不开 OBS
        obs_engine.find_dir = lambda: tmp / "obs_look"
        obs_engine.screen_luid = lambda monitor: LOW
        remove_gpu_key()
        said, before_look = [], len(launched)
        looks = {"两块、录整个屏幕": obs_engine.look_at_gpus(said.append, whole_screen=True),
                 "两块、只抓窗口": obs_engine.look_at_gpus(said.append, whole_screen=False)}
        obs_engine.gpu_luids = lambda: (LOW, LOW)
        looks["只有一块"] = obs_engine.look_at_gpus(said.append, whole_screen=True)
        obs_engine.gpu_luids = lambda: (None, None)
        looks["Windows 太旧"] = obs_engine.look_at_gpus(said.append, whole_screen=True)
        obs_engine.gpu_luids = lambda: (LOW, HIGH)
        obs_engine.adapters = lambda: (_ for _ in ()).throw(ctypes.ArgumentError("想不到的错"))
        looks["出错"] = obs_engine.look_at_gpus(said.append, whole_screen=True)
        obs_engine.adapters = lambda: ADAPTERS
        obs_engine.find_dir = lambda: None
        looks["没有内置 OBS"] = obs_engine.look_at_gpus(said.append, whole_screen=True)
        out[f"① 看到 Apex 启动时只问 Windows、不开 OBS（启动了 {len(launched) - before_look} 次）：两块显卡、录整个屏幕 → "
            f"探编码器时顺便看；只抓窗口、只有一块、没有内置 OBS 不看；查不出几块照录不录整个屏幕；出错只说一句（{looks}）；"
            f"日志写一行（{said[:1]}）"] = (
            looks == {"两块、录整个屏幕": True, "两块、只抓窗口": False, "只有一块": False, "Windows 太旧": True, "出错": True,
                      "没有内置 OBS": False}
            and len(launched) == before_look and len(said) == 5 and f"屏幕接在 {IGPU[0]} 上" in said[0]
            and f"「节能」是 {IGPU[0]}、「高性能」是 {DGPU[0]}" in said[0] and "obs64.exe 的图形设置：没设过" in said[0]
            and "顺便看" in said[0] and "录的是游戏窗口" in said[1] and f"只有一块（{IGPU[0]}）" in said[2]
            and "节能" not in said[3] and "看显卡时出错" in said[4])

        # ②：在后台探编码器那次启动顺便看（不多开一次 OBS），对不上就改图形设置、不重启；下一局开录时 OBS 一启动就对
        probes = []

        def fake_probe(obs_dir, log=print, adapter=None, **k):
            """假的探编码器：记下写的 AdapterIdx；图形设置是「节能」时 OBS 用核显，不然用 N 卡（和 record 的假 OBS 一样）。"""
            probes.append(adapter)
            on_igpu = obs_engine.obs_preference(obs_dir) == "1"
            return {**found, "loaded": obs_engine.loaded_adapter(adapter_log(IGPU, DGPU) if on_igpu else adapter_log(DGPU, IGPU))}

        obs_engine.probe = fake_probe
        lobby_dir = tmp / "obs_lobby"
        obs_engine.find_dir = lambda: lobby_dir
        remove_gpu_key()
        said = []
        obs_engine.warm_up(said.append, check_gpu=True)
        lobby_probes, lobby_pref = list(probes), obs_engine.obs_preference(lobby_dir)
        rec, lines, n = record("after_lobby", lobby_dir)
        out[f"② 在后台探编码器时顺便看（写和开录时一样的 AdapterIdx：{lobby_probes}）：OBS 在没接屏幕的 N 卡上 → 设成「节能」、"
            f"不重启（{[l for l in said if '显卡' in l][:1]}）；下一局开录只启动一次、不写 AdapterIdx、用核显的编码器（启动 {n} 次）"] = (
            lobby_probes == [0] and lobby_pref == "1" and n == 1 and launched[-1]["started"]
            and any("设成「节能」（原来是没设过" in l and "下一局开录时它就用这块显卡" in l for l in said)
            and not launched[-1]["adapter_idx"] and launched[-1]["encoder"] == "h264_texture_amf"
            and not any("不是接着屏幕" in l for l in lines))

        probes.clear()
        said = []
        obs_engine.find_dir = lambda: tmp / "obs_lobby_ok"
        obs_engine.screen_luid = lambda monitor: HIGH  # 屏幕接在 N 卡上，OBS 也在 N 卡上：对得上
        obs_engine.warm_up(said.append, check_gpu=True)
        obs_engine.screen_luid = lambda monitor: LOW
        obs_engine.find_dir = lambda: tmp / "obs_lobby_skip"
        obs_engine.warm_up(said.append, check_gpu=False)  # ① 说不用看（只有一块显卡、只抓窗口）：OBS 在 N 卡上也不管
        obs_engine.screen_luid = boom
        obs_engine.find_dir = lambda: tmp / "obs_lobby_boom"
        obs_engine.warm_up(said.append, check_gpu=True)
        obs_engine.screen_luid = lambda monitor: LOW
        prefs = [obs_engine.obs_preference(tmp / name) for name in ("obs_lobby_ok", "obs_lobby_skip", "obs_lobby_boom")]
        out[f"② 对得上什么都不改；① 说不用看时不写 AdapterIdx、不看；看显卡出错只说一句，编码器照探（写的 AdapterIdx：{probes}，"
            f"图形设置：{prefs}，{[l for l in said if '出错' in l]}）"] = (
            probes == [0, None, 0] and prefs == [None, None, None] and not any("设成" in l for l in said)
            and len(said) == 1 and "在后台看内置 OBS 用的显卡时出错" in said[0] and "不影响录像" in said[0])
        obs_engine.probe = lambda *a, **k: found

        remove_gpu_key()
        recorder.find_window = lambda pid: 999
        recorder.window_capture_has_border = lambda: False
        obs_engine.window_info = lambda hwnd: ("Apex Legends", "Respawn001", 1920, 1080)
        rec, lines, n = record("window", tmp / "obs_window", source="window")
        out[f"只抓游戏窗口（Windows 11）不查显卡：窗口采集跨显卡也抓得到，OBS 在 N 卡上也照常录（启动 {n} 次，{rec.capture_mode}）"] = (
            n == 1 and rec.capture_mode == "window" and launched[-1]["started"] and obs_engine.obs_preference(tmp / "obs_window") is None
            and not any("不是接着屏幕" in l for l in lines))
        desk_rec = obs_engine.EmbeddedRecording("ffmpeg.exe", recorder.Options(source="desktop", audio=True, audio_source="game"),
                                                tmp / "rec_desk_audio", log=lambda *_: None, rules=rules,
                                                obs_dir=tmp / "obs_window", find_pid_name=lambda pid: "r5apex_dx12.exe")
        desk_cap = desk_rec._capture(apex_pid=1234)
        desk_plan = obs_engine.make_plan(rules, desk_rec.options, "obs_nvenc_h264_tex", desk_cap, tmp / "rec_desk_audio")
        desk_kinds = [s["kind"] for s in desk_plan["sources"]]
        out[f"录整个屏幕时仍带上游戏窗口 spec，不丢「只录游戏声音」音轨（{desk_cap.get('mode')}，{desk_kinds}）"] = (
            desk_cap["mode"] == "monitor" and desk_cap["spec"] == "Apex Legends:Respawn001:r5apex_dx12.exe"
            and "wasapi_process_output_capture" in desk_kinds and desk_plan["audio_tracks"] == ["game"])

        # 录整个屏幕录游戏所在的那块（PR #96 原来录主显示器：Apex 开在副屏上就录错屏）
        monitors = {111: ("MON", 1920, 1080), 222: ("MON2", 2560, 1440)}
        obs_engine.monitor_of = lambda hwnd=None: 222 if hwnd else 111  # 游戏在副屏 222 上，主显示器是 111
        obs_engine.monitor_device = lambda hmonitor: monitors.get(hmonitor, (None, None, None))
        side = desk_rec._capture(apex_pid=1234)
        side_plan = obs_engine.make_plan(rules, desk_rec.options, "obs_nvenc_h264_tex", side, tmp / "rec_desk_audio")
        side_id = side_plan["sources"][0]["settings"]["monitor_id"]
        win_rec = obs_engine.EmbeddedRecording("ffmpeg.exe", recorder.Options(source="window", audio=False),
                                               tmp / "rec_side_window", log=lambda *_: None, rules=rules,
                                               obs_dir=tmp / "obs_window", find_pid_name=lambda pid: "r5apex_dx12.exe")
        side_win = win_rec._capture(apex_pid=1234)
        side_win_plan = obs_engine.make_plan(rules, win_rec.options, "obs_nvenc_h264_tex", side_win, tmp / "rec_side_window")
        hidden_id = side_win_plan["sources"][1]["settings"]["monitor_id"]
        obs_engine.monitor_device = lambda hmonitor: (None, None, None)  # 读不到游戏那块
        unreadable = desk_rec._capture(apex_pid=1234)
        recorder.find_window = lambda pid: None  # 找不到游戏窗口
        obs_engine.monitor_device = lambda hmonitor: monitors.get(hmonitor, (None, None, None))
        no_window = desk_rec._capture(apex_pid=1234)
        recorder.find_window = lambda pid: 999
        obs_engine.monitor_of = lambda hwnd=None: 111
        out[f"Apex 开在副屏上：录整个屏幕录副屏（{side['monitor_id']}，{side['size']}，显卡按 {side['hmonitor']} 找），"
            f"只抓窗口时藏着的显示器采集也是副屏（{hidden_id}）；读不到那块（{unreadable['monitor_id']}）、找不到窗口"
            f"（{no_window['monitor_id']}）才录主显示器"] = (
            side["mode"] == "monitor" and side["monitor_id"] == "MON2" and side["size"] == (2560, 1440)
            and side["hmonitor"] == 222 and side_id == "MON2"
            and side_win["mode"] == "window" and side_win["hmonitor"] == 222 and hidden_id == "MON2"
            and unreadable["monitor_id"] == "MON" and unreadable["hmonitor"] == 111 and unreadable["size"] == (1920, 1080)
            and no_window["monitor_id"] == "MON" and no_window["hmonitor"] == 111 and no_window["spec"] is None)

        remove_gpu_key()
        capture.set_preference(obs_engine.exe_path(tmp / "obs_set"), "2")
        got = obs_engine.obs_gpu(tmp / "obs_set", 111, ADAPTERS)
        plain = obs_engine.obs_gpu(tmp / "obs_plain", 111, ADAPTERS)
        out[f"OBS 用哪块显卡：图形设置选过「高性能」→ 不写 AdapterIdx、用 N 卡的编码器（{got}）；没选过照旧找接屏幕的那块（{plain}）"] = (
            got == {"adapter": None, "gpu": "nvenc", "prefer": "nvenc"}
            and plain == {"adapter": 0, "gpu": "amf", "prefer": None})
    finally:
        for name, value in real.items():
            setattr(obs_engine, name, value)
        recorder.find_window, recorder.window_capture_has_border = real_rec
        remove_gpu_key()
        capture.GPU_PREFS_KEY = real_key
    return out


def match_checks(tmp):
    out = {}
    warmed, recovered, looked = [], [], []
    # look_at_gpus（看到 Apex 启动时只问 Windows）说要看显卡：在后台探编码器时带上 check_gpu
    engine = SimpleNamespace(warm_up=lambda log=print, check_gpu=False: warmed.append(check_gpu),
                             look_at_gpus=lambda log=print, whole_screen=True: looked.append(whole_screen) or True,
                             recover_leftovers=lambda ffmpeg, out_dir, log=print, before=None: recovered.append(before))
    FakeEngineRec.made = []
    settings = {"recording_enabled": True}
    real_find, real_border = recorder.find_ffmpeg, recorder.window_capture_has_border
    recorder.find_ffmpeg = lambda *a, **k: "ffmpeg.exe"
    recorder.window_capture_has_border = lambda: False  # Windows 11：只抓游戏窗口
    now = [1000.0]
    clock = lambda: now[0]  # noqa: E731
    try:
        t0 = time.time()
        mr = match_recording.MatchRecorder(lambda s: None, settings=lambda: settings, data_dir=tmp, factory=FakeEngineRec,
                                           engine=engine, find_pid=lambda: 1, clock=clock)
        time.sleep(0.1)
        mr._warm_up(None, now[0])  # 刚开始记录（看到 Apex 启动）、还没认出大厅：不探
        early = list(warmed)
        mr._warm_up("lobby", now[0])  # 第一次认出大厅：在后台探
        mr._warm_up("lobby", now[0])  # 只探一次
        time.sleep(0.2)
        mr._start(SimpleNamespace(started=1, state="alive", saw_start=True))
        mr._start(SimpleNamespace(started=2, state="alive", saw_start=True))
        for w in mr.workers:
            w.join(5)
        late_warmed = []
        late = match_recording.MatchRecorder(lambda s: None, settings=lambda: settings, data_dir=tmp, factory=FakeEngineRec,
                                             engine=SimpleNamespace(warm_up=lambda log=print, **k: late_warmed.append(now[0]),
                                                                    look_at_gpus=lambda **k: False),
                                             find_pid=lambda: 1, clock=clock)
        start_at = now[0]
        now[0] = start_at + match_recording.WARM_UP_SECONDS - 1
        late._warm_up(None, now[0])  # 一直没认出大厅：开始记录 WARM_UP_SECONDS 秒以后才探
        now[0] = start_at + match_recording.WARM_UP_SECONDS + 1
        late._warm_up(None, now[0])
        time.sleep(0.2)
        first_warmed = []
        first = match_recording.MatchRecorder(lambda s: None, settings=lambda: settings, data_dir=tmp, factory=FakeEngineRec,
                                              engine=SimpleNamespace(warm_up=lambda log=print, **k: first_warmed.append("不该探"),
                                                                     look_at_gpus=lambda **k: False,
                                                                     recover_leftovers=lambda *a, **k: []),
                                              find_pid=lambda: 1, clock=clock)
        first._start(SimpleNamespace(started=3, state="alive", saw_start=True))  # 先开录了（开录时自己会探）：后台不再探
        first._warm_up("lobby", now[0] + 999)
        for w in first.workers:
            w.join(5)
        time.sleep(0.1)
        off = match_recording.MatchRecorder(lambda s: None, settings=lambda: {}, data_dir=tmp, factory=FakeEngineRec,
                                            engine=SimpleNamespace(warm_up=lambda log=print: warmed.append("不该探")),
                                            find_pid=lambda: 1)
        off._warm_up("lobby", time.monotonic() + 999)
        obs_settings = {"recording_enabled": True, "recording_strategy": "obs"}
        fake_obs = SimpleNamespace(running=lambda: True, find_exe=lambda *a: None, launch=lambda exe: False)
        picked = []

        class ObsRec(FakeEngineRec):
            def __init__(self, *a, settings=None, **k):
                picked.append("obs")
                super().__init__(*a, **k)

        mr3 = match_recording.MatchRecorder(lambda s: None, settings=lambda: obs_settings, data_dir=tmp, factory=FakeEngineRec,
                                            obs_factory=ObsRec, obs=fake_obs, find_pid=lambda: 1,
                                            engine=SimpleNamespace(warm_up=lambda log=print: warmed.append("不该探"),
                                                                   recover_leftovers=lambda *a, **k: []))
        mr3._ensure_obs = lambda settings=None: "running"
        mr3._start(SimpleNamespace(started=1, state="alive", saw_start=True))
        mr3._warm_up("lobby", time.monotonic() + 999)
        time.sleep(0.1)
        whole = {}
        for name, extra, border in (("录整个屏幕", {"recording_source": "desktop"}, False), ("Windows 10", {}, True)):
            seen, probed = [], []
            recorder.window_capture_has_border = lambda b=border: b
            one = match_recording.MatchRecorder(
                lambda s: None, settings=lambda e=extra: {"recording_enabled": True, **e}, data_dir=tmp, factory=FakeEngineRec,
                engine=SimpleNamespace(warm_up=lambda log=print, check_gpu=False, p=probed: p.append(check_gpu),
                                       look_at_gpus=lambda log=print, whole_screen=True, s=seen: s.append(whole_screen) or False),
                find_pid=lambda: 1, clock=clock)
            time.sleep(0.1)
            one._warm_up("lobby", now[0])
            time.sleep(0.1)
            whole[name] = (seen, probed)
    finally:
        recorder.find_ffmpeg, recorder.window_capture_has_border = real_find, real_border
    out[f"记录程序：录制策略'Evo'用内置 OBS 录；录像开着时第一次认出大厅才在后台先探编码器、只探一次（{early} → {warmed}），"
        f"关着不探；第一次开录后收拾上次没录完的、只收拾这一局开录前的（{len(recovered)} 次）；录制策略 OBS 照旧用玩家的 OBS"] = (
        early == [] and warmed == [True] and len(FakeEngineRec.made) == 4 and picked == ["obs"] and off.rec is None
        and len(recovered) == 1 and recovered[0] is not None and t0 <= recovered[0] <= time.time())
    out[f"记录程序：一直没认出大厅时，开始记录 {match_recording.WARM_UP_SECONDS} 秒以后才在后台探（{late_warmed}）；"
        f"先开录了就不再在后台探（{first_warmed}）（反馈版 #71：不在 Apex 刚启动、显卡正忙时探）"] = (
        late_warmed == [start_at + match_recording.WARM_UP_SECONDS + 1] and first_warmed == [])
    out[f"记录程序：看到 Apex 启动时在后台看一眼显卡（只问 Windows），告诉它开录时录不录整个屏幕（Windows 11 只抓窗口 {looked}；"
        f"{ {k: v[0] for k, v in whole.items()} }）；它说要看，在后台探编码器时顺便看内置 OBS 用的显卡（{warmed}），"
        f"说不用看（只有一块显卡）就不看（{ {k: v[1] for k, v in whole.items()} }）"] = (
        looked == [False] and warmed == [True]
        and whole == {"录整个屏幕": ([True], [False]), "Windows 10": ([True], [False])})
    return out


def packaging_checks(tmp):
    """打包：tools/build.py 的 add_obs（用一个假的小 OBS 文件夹，不复制真的 99 MB）；小插件的源码改过了、dist/obs 没重做时停下
    （obs_lite.stale 对 dist/obs 里记的指纹，源码用临时复制的几份，不碰真的）。"""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import build
    import obs_lite
    out = {}
    sources = tmp / "fake_sources"
    sources.mkdir()
    copies = []
    for f in obs_lite.FINGERPRINT_FILES:
        shutil.copy(f, sources / Path(f).name)
        copies.append(sources / Path(f).name)
    fake = tmp / "fake_obs_build"
    for rel, data in (("bin/64bit/obs64.exe", b"exe"), ("core/obs-websocket/obs-websocket.dll", b"x" * 16384),
                      ("config/obs-studio/global.ini", b"[General]"), ("BUILD.txt", "OBS Studio 33.0.1.0，从……".encode())):
        (fake / rel).parent.mkdir(parents=True, exist_ok=True)
        (fake / rel).write_bytes(data)
    real = build.OBS_BUILD, build.DIST, obs_lite.FINGERPRINT_FILES

    def pack():
        """打一次，返回停下的原因（打成了是 None）。"""
        shutil.rmtree(build.DIST / "obs", ignore_errors=True)
        try:
            build.add_obs()
            return None
        except SystemExit as e:
            return str(e)
    try:
        build.OBS_BUILD, build.DIST = fake, tmp / "pack" / "Evo"
        obs_lite.FINGERPRINT_FILES = copies
        (fake / obs_lite.FINGERPRINT_NAME).write_text(json.dumps({"files": obs_lite.fingerprint()}), encoding="utf-8")
        (build.DIST / "licenses").mkdir(parents=True)
        (build.DIST / "licenses" / "README.txt").write_text("", encoding="utf-8")
        first = pack()
        packed = build.DIST / "obs"
        note = (build.DIST / "licenses" / "README.txt").read_text(encoding="utf-8")
        copied = ((packed / "bin/64bit/obs64.exe").exists() and not (packed / "config").exists()
                  and (packed / "BUILD.txt").exists())
        with open(copies[1], "a", encoding="utf-8") as f:  # 改了控制插件的源码，忘了重做 dist/obs
            f.write("\n/* 改了一行 */\n")
        edited = pack()
        (fake / obs_lite.FINGERPRINT_NAME).unlink()  # 旧的精简版：没有指纹
        old = pack()
        (fake / obs_lite.FINGERPRINT_NAME).write_text(json.dumps({"files": obs_lite.fingerprint()}), encoding="utf-8")
        redone = pack()  # 重做以后（指纹又对上了）照常打
        (fake / "core/obs-websocket/obs-websocket.dll").write_bytes(b"x" * 1_200_000)  # OBS 原来的控制接口
        original = pack()
    finally:
        build.OBS_BUILD, build.DIST, obs_lite.FINGERPRINT_FILES = real
    out[f"打包：内置 OBS 放进 Evo\\obs，不带 config；许可证说明写上 OBS 33.0.1、GPL、源码地址（{first or '打成了'}）"] = (
        first is None and copied and "OBS Studio 33.0.1" in note and "GPL" in note and "github.com/obsproject/obs-studio" in note)
    out[f"打包：小插件的源码改过了、dist/obs 没重做就停下（{edited}）；没有指纹的旧精简版也停下（{old}）；"
        f"重做以后照常打；控制接口是 OBS 原来的就不打包（{original[:30] if original else original}…）"] = (
        edited is not None and "obs_evo_control.c" in edited and "python tools/obs_lite.py" in edited
        and old is not None and "没有记源码的指纹" in old and redone is None
        and original is not None and "不是 Evo 的控制插件" in original)
    return out


def lock_checks(tmp):
    """设置文件的锁：一个用着时另一个等；等不到（timeout）也照样往下做，不卡死。"""
    out = {}
    fake = tmp / "lockobs"
    box = {}
    with obs_engine.config_lock(fake, timeout=1) as first:
        def other():
            t0 = time.monotonic()
            with obs_engine.config_lock(fake, timeout=0.4) as got:
                box["got"], box["took"] = got, time.monotonic() - t0
        worker = threading.Thread(target=other)
        worker.start()
        worker.join(3)
    with obs_engine.config_lock(fake, timeout=0.4) as later:
        pass
    out[f"设置文件的锁：一个用着时另一个等不到（等了 {box.get('took', 0):.1f} 秒）照样往下做；用完了别的能拿到"] = (
        first is True and box.get("got") is False and 0.3 < box.get("took", 0) < 1.5 and later is True)
    return out


def recover_checks(tmp, ffmpeg, sample):
    """Evo 崩了以后：_recording_obs 里 OBS 录到一半的文件。sample：一段真的 MP4（真录那段）。"""
    out = {}
    out_dir = tmp / "收尾"
    left = out_dir / obs_engine.TEMP_DIR_NAME
    left.mkdir(parents=True)
    old = left / "2026-11-29 22-10-05.mp4"
    shutil.copy2(sample, old)
    empty = left / "2026-11-29 23-00-00.mp4"
    empty.write_bytes(b"")
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    os.utime(empty, (time.time() - 3600, time.time() - 3600))
    cutoff = time.time()
    time.sleep(0.1)  # Windows 记文件时间的钟约 15 毫秒走一格：紧接着写的文件可能记得比 cutoff 还早（真录时 OBS 要启动一两秒才写）
    current = left / "2026-11-30 21-00-00.mp4"  # 这一局正在写的（开录以后才改过）
    shutil.copy2(sample, current)
    os.utime(current, None)  # copy2 连修改时间一起复制了：改成现在
    logs = []
    done = obs_engine.recover_leftovers(ffmpeg, out_dir, log=logs.append, before=cutoff)
    made = out_dir / "2026-11" / "2026-11-29_221005_未完成.mp4"
    meta = json.loads(made.with_suffix(".json").read_text(encoding="utf-8")) if made.exists() else {}
    out[f"Evo 崩了以后：上次录到一半的转成 MP4（{[p.name for p in done]}），名字照开始的时刻加'_未完成'，有 .json、缩略图；"
        f"空文件删掉；这一局正在写的不动（{logs}）"] = (
        done == [made] and made.exists() and meta.get("obs", {}).get("unfinished") is True and meta.get("duration")
        and made.with_suffix(".jpg").exists() and not old.exists() and not empty.exists() and current.exists())
    return out


def mic_checks(tmp):
    """测试麦克风（真用内置 OBS 录 1 秒默认麦克风；没有麦克风也照样录一段没声音的）。"""
    out = {}
    obs_dir = obs_engine.find_dir()
    seen = []
    check = obs_engine.MicCheck(obs_dir, tmp / "mic", 1.0)
    check.start()
    t0 = time.monotonic()
    while check.is_alive() and time.monotonic() - t0 < 30:
        seen.append(check.status()["state"])
        time.sleep(0.05)
    check.join(5)
    states = [s for i, s in enumerate(seen) if i == 0 or s != seen[i - 1]]
    info = recorder.run_ffmpeg(recorder.find_ffmpeg(), ["-i", str(check.path)])[1] if check.path else ""
    out[f"测试麦克风：先在准备（OBS 启动）、再录、录完（{states}），文件里有一条声音（{check.error or 'MP4'}）"] = (
        states[:1] == ["starting"] and "recording" in states and check.state == "done" and check.path is not None
        and len(re.findall(r"Stream #0:\d+.*?: Audio", info)) == 1)
    return out


def outside_connections(pid):
    """这个进程连过的不是本机的地址（netstat）。"""
    text = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, errors="replace").stdout
    addrs = [line.split()[2] for line in text.splitlines() if line.strip().endswith(f" {pid}") and len(line.split()) >= 5]
    return [a for a in addrs if not a.startswith(("127.0.0.1", "[::1]", "0.0.0.0", "[::]", "*"))]


HIDDEN_WINDOWS = r"""
import ctypes, ctypes.wintypes as wt, sys, time
u = ctypes.windll.user32
u.CreateWindowExW.restype = wt.HWND
u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
a = u.CreateWindowExW(0x40000, "STATIC", "OBS 33.0.1 - 便携模式 - 配置文件: Evo - 场景: Evo", 0x00CF0000, 0, 0, 300, 200,
                      None, None, None, None)
b = u.CreateWindowExW(0x40000, "STATIC", "别的窗口", 0x00CF0000, 0, 0, 300, 200, None, None, None, None)
print(a, b, flush=True)
msg = wt.MSG()
end = time.monotonic() + 20
while time.monotonic() < end:  # 像 OBS（Qt）一样处理窗口消息；argv[1] 是 busy 时不处理（像 OBS 加载时主线程忙）
    while sys.argv[1] != "busy" and u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
        u.DispatchMessageW(ctypes.byref(msg))
    time.sleep(0.01)
"""


def calm_checks():
    """内置 OBS 启动收尾时让它藏着的主窗口要前台（反馈版 #26）：玩家在打游戏时 Windows 改成在任务栏上闪它，任务栏一直盖在
    无边框全屏的游戏上。calm_obs_windows 把它的主窗口设成工具窗口（任务栏上没有它）、让它别闪。用一个进程开两个藏着的窗口
    （一个标题像 OBS 的主窗口）试：只动像 OBS 主窗口的那个。"""
    base = getattr(sys, "_base_executable", sys.executable)
    child = subprocess.Popen([base, "-c", HIDDEN_WINDOWS, "pump"], stdout=subprocess.PIPE, text=True)
    busy = subprocess.Popen([base, "-c", HIDDEN_WINDOWS, "busy"], stdout=subprocess.PIPE, text=True)
    try:
        main_win, other = (int(v) for v in child.stdout.readline().split())
        busy.stdout.readline()
        result = obs_engine.calm_obs_windows(child.pid, None, seconds=1.2)
        time.sleep(0.2)
        ex_main = obs_engine._user32.GetWindowLongPtrW(main_win, obs_engine.GWL_EXSTYLE)
        ex_other = obs_engine._user32.GetWindowLongPtrW(other, obs_engine.GWL_EXSTYLE)
        quick = time.monotonic()
        obs_engine.calm_obs_windows(child.pid, None, seconds=5, alive=lambda: False)
        quick = time.monotonic() - quick
        stuck = time.monotonic()
        on_busy = obs_engine.calm_obs_windows(busy.pid, None, seconds=1.2)
        stuck = time.monotonic() - stuck
    finally:
        child.kill()
        busy.kill()
    tool = obs_engine.WS_EX_TOOLWINDOW
    return {f"任务栏别闪（#26）：像 OBS 主窗口的那个设成工具窗口、去掉'放上任务栏'，每秒让它别闪（{result}）；别的窗口不动；"
            f"OBS 退出了马上不看（{quick:.2f} 秒）；OBS 主线程忙着不处理消息时也不卡住（{stuck:.2f} 秒，{on_busy}）": (
                result["tool"] == 1 and 1 <= result["stopped"] <= 2 and result["restored"] == 0
                and ex_main & tool and not ex_main & obs_engine.WS_EX_APPWINDOW
                and not ex_other & tool and ex_other & obs_engine.WS_EX_APPWINDOW and quick < 0.5
                and stuck < 2.5 and on_busy["tool"] == 1)}


def hook_free_checks():
    """精简版 OBS 里没有"游戏采集"（注入游戏）用的文件（2026-12-01 用户定的，R-01 审核；tools/obs_lite.py 的 DROP_HOOK）：
    graphics-hook、inject-helper、get-graphics-offsets、Vulkan 层的清单。BUILD.txt 里写着去掉了。没有 dist/obs 就跳过。"""
    obs_dir = obs_engine.find_dir()
    if obs_dir is None:
        return {}
    patterns = ("graphics-hook*", "inject-helper*", "get-graphics-offsets*", "obs-vulkan*")
    found = sorted(str(p.relative_to(obs_dir)) for pattern in patterns for p in obs_dir.rglob(pattern)
                   if "config" not in p.relative_to(obs_dir).parts)
    build = (obs_dir / "BUILD.txt").read_text(encoding="utf-8") if (obs_dir / "BUILD.txt").is_file() else ""
    return {f"精简版 OBS 里没有游戏采集（注入游戏）用的文件（{found or '没有'}），BUILD.txt 写着去掉了，win-capture 本身还在": (
        found == [] and "游戏采集" in build and "graphics-hook64.dll" in build
        and (obs_dir / "core" / "win-capture" / "win-capture.dll").is_file())}


def real_checks(tmp):
    out = {}
    obs_dir = obs_engine.find_dir()
    ffmpeg = recorder.find_ffmpeg()
    if obs_dir is None or ffmpeg is None:
        print("  （没有精简版 OBS（先运行 python tools/obs_lite.py）或 ffmpeg：跳过真录的那些）")
        return out
    rules = recorder.load_rules()
    available = obs_engine.available_encoders(obs_dir, log=print)
    if obs_engine.pick_encoder(rules, "h264", available)[1] is None:
        print(f"  （这台电脑的 OBS 没有显卡编码器（{available}）：跳过真录的那些）")
        return out
    crashes = obs_engine.config_dir(obs_dir) / "crashes"
    before = set(crashes.glob("*")) if crashes.exists() else set()
    out_dir = tmp / "录像"
    logs = []
    rec = obs_engine.EmbeddedRecording(ffmpeg, recorder.Options(source="desktop", size="1080p", fps=60, audio=True,
                                                                audio_source="system", mic=True),
                                       out_dir, log=logs.append, rules=rules, obs_dir=obs_dir)
    rec.start(None)
    proc = rec.proc
    windows = obs_engine.windows_of(proc.pid, visible_only=True)
    mains = [h for h in obs_engine.windows_of(proc.pid) if obs_engine._title(h).startswith("OBS ")]
    tool = [bool(obs_engine._user32.GetWindowLongPtrW(h, obs_engine.GWL_EXSTYLE) & obs_engine.WS_EX_TOOLWINDOW) for h in mains]
    focus = rec._ask("status")
    calm = [(bool(obs_engine._user32.GetWindowLongPtrW(h, obs_engine.GWL_EXSTYLE) & 0x08000000),  # WS_EX_NOACTIVATE
             bool(obs_engine._user32.IsWindowEnabled(h))) for h in mains]
    time.sleep(0.5)
    rec.mark("knocked")
    away = outside_connections(proc.pid)
    time.sleep(1.5)
    rec.poll()
    mp4 = rec.finish({"mode": "测试"})
    meta = json.loads(mp4.with_suffix(".json").read_text(encoding="utf-8")) if mp4 else {}
    info = recorder.run_ffmpeg(ffmpeg, ["-i", str(mp4)])[1] if mp4 else ""
    video = re.search(r"Video: (\w+).*?, (\d+x\d+).*?, ([\d.]+) fps", info)
    t = (meta.get("events") or [{}])[0].get("t")
    out[f"真录整个主显示器 2 秒：MP4 在月份文件夹里（{mp4 and mp4.relative_to(out_dir)}），{video and video.groups()}，"
        f"时长 {meta.get('duration')} 秒；日志写明内置 OBS（{logs[:1]}）"] = (
        mp4 is not None and mp4.parent.parent == out_dir and video is not None and video.group(1) == "h264"
        and video.group(2) == "1920x1080" and float(video.group(3)) == 60 and 1.5 < (meta.get("duration") or 0) < 3.5
        and any("内置 OBS" in line and "开始" in line for line in logs))
    out["录好的 MP4 旁边的 .json、.jpg 是隐藏文件（反馈版 #12）"] = (
        mp4 is not None and recorder.is_hidden(mp4.with_suffix(".json")) and recorder.is_hidden(mp4.with_suffix(".jpg")))
    out[f".json：写着内置 OBS、编码器、码率、整个屏幕、三条音轨；倒地在 {t} 秒（应约 0.5）"] = (
        meta.get("options", {}).get("engine") == "obs" and meta.get("obs", {}).get("embedded") is True
        and meta.get("encoder") in rules["obs_encoders"]["h264"] and meta.get("bitrate") and t is not None and 0.3 < t < 1.2
        and meta.get("options", {}).get("source") == "desktop" and meta.get("audio") == {"tracks": ["mix", "system", "mic"]})
    audio = re.findall(r"Stream #0:\d+.*?: Audio: .*", info)
    titles = [t.strip() for t in re.findall(r"handler_name\s*: (.+)", info)[1:]]  # 第一个是画面（OBS Video Handler）
    out[f"MP4 里三条音轨写着名字（{titles}），只有第 1 条是默认（{['default' in a for a in audio]}；OBS 录的原来每条都叫"
        f" OBS Audio Handler、都是默认）"] = (
        titles == ["混音", "电脑上所有的声音", "麦克风"] and ["(default)" in a for a in audio] == [True, False, False])
    out[f"开始录时内置 OBS 藏着的主窗口已经设成工具窗口（任务栏上没有它、不会一直闪，#26；{tool}）"] = tool == [True]
    out[f"控制插件在 OBS 加载完时把主窗口设成不接受激活、禁用（要不到前台，2026-12-01 用户碰到 Apex 被切到后台；"
        f"{calm}），status 里报着拿走前台的次数（{ {k: focus.get(k) for k in ('fg_taken', 'fg_returned', 'noactivate')} }）"] = (
        calm == [(True, False)] and focus.get("noactivate") is True and "fg_taken" in focus and "fg_returned" in focus)
    want = obs_engine.adapter_for(obs_engine.monitor_of(None))
    out[f"内置 OBS 用的是接着主显示器的那块显卡（Evo 挑的 {want}，OBS 日志里 {rec.gpu}），开录日志、.json 里写着"] = (
        want[1] is not None and rec.gpu == want[1].strip() and any(f"显卡 {rec.gpu}" in line for line in logs)
        and meta.get("obs", {}).get("gpu") == rec.gpu)
    out[f"全程看不到 OBS（窗口 {windows}）；内置 OBS 不连外网（{away or '没有'}）；录完 OBS 关了、临时文件夹清空、没有崩溃报告"] = (
        windows == [] and away == [] and proc.poll() is not None
        and not list((out_dir / obs_engine.TEMP_DIR_NAME).glob("*"))
        and (set(crashes.glob("*")) if crashes.exists() else set()) == before)

    logs = []
    rec = obs_engine.EmbeddedRecording(ffmpeg, recorder.Options(source="desktop", size="720p", fps=30, audio=False),
                                       out_dir, log=logs.append, rules=rules, obs_dir=obs_dir)
    rec.start(None)
    time.sleep(7)  # OBS 每隔几秒才往文件里写一次（混合 MP4 的一段）：录 2.5 秒就没了的话文件还是空的
    rec.proc.kill()  # OBS 没了（崩了、被结束）
    rec.proc.wait(5)
    rec._next_status = 0
    t0 = time.monotonic()
    rec.poll()
    mp4 = rec.finish({})
    took = time.monotonic() - t0
    out[f"录到一半 OBS 没了：问状态时发现、日志说一次（{[l for l in logs if '不录了' in l]}），不卡住（{took:.1f} 秒），"
        f"录到的那段照常收（{mp4 and mp4.name}）"] = (
        rec.lost and sum("不录了" in line for line in logs) == 1 and took < 15 and mp4 is not None)
    if mp4:
        out.update(recover_checks(tmp, ffmpeg, mp4))
    out.update(mic_checks(tmp))
    return out


def main():
    print("内置 OBS 录像（录制策略 Evo 的新录法）")
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder).resolve()
        checks = unit_checks(tmp)
        checks.update(pipe_checks())
        checks.update(probe_checks(tmp))
        checks.update(adapter_checks(tmp))
        checks.update(match_checks(tmp))
        checks.update(lock_checks(tmp))
        checks.update(calm_checks())
        checks.update(hook_free_checks())
        checks.update(packaging_checks(tmp))
        checks.update(real_checks(tmp))
        shutil.rmtree(tmp, ignore_errors=True)
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
