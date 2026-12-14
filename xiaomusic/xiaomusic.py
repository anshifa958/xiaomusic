#!/usr/bin/env python3
import asyncio
import json
import logging
import math
import os
import random
import re
import time
from logging.handlers import RotatingFileHandler

import aiohttp

from xiaomusic import __version__
from xiaomusic.audio_playback import fill_missing_duration, inspect_audio
from xiaomusic.auth import AuthManager
from xiaomusic.command_handler import CommandHandler
from xiaomusic.config import Config
from xiaomusic.config_manager import ConfigManager
from xiaomusic.const import (
    PLAY_TYPE_ALL,
    PLAY_TYPE_ONE,
    PLAY_TYPE_RND,
    PLAY_TYPE_SEQ,
    PLAY_TYPE_SIN,
)
from xiaomusic.conversation import ConversationPoller
from xiaomusic.crontab import Crontab
from xiaomusic.device_manager import DeviceManager
from xiaomusic.events import CONFIG_CHANGED, DEVICE_CONFIG_CHANGED, EventBus
from xiaomusic.music_library import MusicLibrary
from xiaomusic.music_matching import voice_song_matches, voice_song_parts
from xiaomusic.native_queue import build_native_queue, get_playlist_tracks
from xiaomusic.online_music import OnlineMusicService
from xiaomusic.platform_music import platform_music_service
from xiaomusic.plugin import PluginManager
from xiaomusic.utils.network_utils import download_plugin_audio, downloadfile
from xiaomusic.utils.system_utils import deepcopy_data_no_sensitive_info
from xiaomusic.utils.text_utils import chinese_to_number
from xiaomusic.voice_preference import get_voice_provider


class XiaoMusic:
    def __init__(self, config: Config):
        self.config = config

        # 初始化事件总线
        self.event_bus = EventBus()

        # 初始化认证管理器（延迟初始化部分属性）
        self.auth_manager = None

        # 初始化设备管理器（延迟初始化）
        self.device_manager = None

        self.running_task = []
        self._platform_queues = {}
        self._platform_queue_tasks = {}

        # 音乐库管理器（延迟初始化，在配置准备好之后）
        self.music_library = None

        # 命令处理器（延迟初始化，在配置准备好之后）
        self.command_handler = None

        # 配置管理器（延迟初始化）
        self.config_manager = None

        # 初始化配置
        self.init_config()

        # 初始化文件监控管理器
        self.file_watcher = None

        # 初始化在线音乐服务（延迟初始化，在 js_plugin_manager 之后）
        self.online_music_service = None

        # 初始化对话轮询器（延迟初始化，在配置和服务准备好之后）
        self.conversation_poller = None

        # 初始化日志
        self.setup_logger()

        # 计划任务
        self.crontab = Crontab(self.log)

        # 初始化 JS 插件管理器
        try:
            from xiaomusic.js_plugin_manager import JSPluginManager

            self.js_plugin_manager = JSPluginManager(self)
            self.log.info("JS Plugin Manager initialized successfully")
            self.js_plugin_manager.start_auto_convert()
        except Exception as e:
            self.log.error(f"Failed to initialize JS Plugin Manager: {e}")
            self.js_plugin_manager = None

        # 初始化 JS 插件适配器
        try:
            from xiaomusic.js_adapter import JSAdapter

            self.js_adapter = JSAdapter(self)
            self.log.info("JS Adapter initialized successfully")
        except Exception as e:
            self.log.error(f"Failed to initialize JS Adapter: {e}")

        # 初始化配置管理器（在日志准备好之后）
        self.config_manager = ConfigManager(
            config=self.config,
            log=self.log,
        )

        # 尝试从设置里加载配置
        config_data = self.config_manager.try_init_setting()
        if config_data:
            self.update_config_from_setting(config_data)

        # 初始化音乐库管理器（在配置准备好之后）
        self.music_library = MusicLibrary(
            config=self.config,
            log=self.log,
            event_bus=self.event_bus,
        )

        # 启动时重新生成一次播放列表
        self.music_library.gen_all_music_list()

        # 初始化在线音乐服务（在 js_plugin_manager 准备好之后）
        self.online_music_service = OnlineMusicService(
            log=self.log,
            js_plugin_manager=self.js_plugin_manager,
            xiaomusic_instance=self,  # 传递xiaomusic实例
        )

        # 初始化设备管理器（在配置准备好之后）
        self.device_manager = DeviceManager(
            config=self.config,
            log=self.log,
            xiaomusic=self,
        )

        # 初始化认证管理器（在配置和设备管理器准备好之后）
        self.auth_manager = AuthManager(
            config=self.config,
            log=self.log,
            device_manager=self.device_manager,
        )

        # 初始化插件
        self.plugin_manager = PluginManager(self)

        # 初始化对话轮询器（在 device_id_did 准备好之后）
        self.conversation_poller = ConversationPoller(
            config=self.config,
            log=self.log,
            auth_manager=self.auth_manager,
            device_manager=self.device_manager,
        )

        # 初始化命令处理器（在所有依赖准备好之后）
        self.command_handler = CommandHandler(
            config=self.config,
            log=self.log,
            xiaomusic_instance=self,
        )

        # 订阅配置变更事件
        self.event_bus.subscribe(CONFIG_CHANGED, self.save_cur_config)
        self.event_bus.subscribe(DEVICE_CONFIG_CHANGED, self.save_cur_config)

        debug_config = deepcopy_data_no_sensitive_info(self.config)
        self.log.info(f"Startup OK. {debug_config}")

        if self.config.conf_path == self.config.music_path:
            self.log.warning("配置文件目录和音乐目录建议设置为不同的目录")

    def init_config(self):
        if not os.path.exists(self.config.music_path):
            os.makedirs(self.config.music_path)

        if not os.path.exists(self.config.download_path):
            os.makedirs(self.config.download_path)

        songs_cache_dir = os.path.join(
            self.config.cache_dir, self.config.cache_song_name
        )
        if getattr(self.config, "cache_max_size_mb", 0) > 0 and not os.path.exists(
            songs_cache_dir
        ):
            os.makedirs(songs_cache_dir, exist_ok=True)

        self.continue_play = self.config.continue_play

    def setup_logger(self):
        log_format = f"%(asctime)s [{__version__}] [%(levelname)s] %(filename)s:%(lineno)d: %(message)s"
        date_format = "[%Y-%m-%d %H:%M:%S]"
        formatter = logging.Formatter(fmt=log_format, datefmt=date_format)

        self.log = logging.getLogger("xiaomusic")
        self.log.handlers.clear()  # 清除已有的 handlers
        self.log.setLevel(logging.DEBUG if self.config.verbose else logging.INFO)

        # 文件日志处理器
        log_file = self.config.log_file
        log_path = os.path.dirname(log_file)
        if log_path and not os.path.exists(log_path):
            os.makedirs(log_path)
        if os.path.exists(log_file):
            try:
                os.remove(log_file)
            except Exception as e:
                print(f"无法删除旧日志文件: {log_file} {e}")

        file_handler = RotatingFileHandler(
            self.config.log_file,
            maxBytes=10 * 1024 * 1024,
            backupCount=1,
            encoding="utf-8",
        )
        file_handler.stream.flush()
        file_handler.setFormatter(formatter)
        self.log.addHandler(file_handler)

        # 控制台日志处理器
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        self.log.addHandler(console_handler)

    def start_file_watch(self):
        """Local music watching is unavailable in the online-only edition."""
        return None

    def stop_file_watch(self):
        return None

    async def run_forever(self):
        self.log.info("run_forever start")
        self.music_library.try_gen_all_music_tag()  # 事件循环开始后调用一次
        self.crontab.start()
        # 取配置 enable_file_watch 循环开始时调用一次，控制目录监控开关
        if self.config.enable_file_watch:
            self.start_file_watch()
        await self.auth_manager.init_all_data()
        # 启动对话循环，传递回调函数
        await self.conversation_poller.run_conversation_loop(
            self.do_check_cmd, self.reset_timer_when_answer
        )

    # 匹配命令
    async def do_check_cmd(self, did="", query="", ctrl_panel=True, **kwargs):
        """检查并执行命令（委托给 command_handler）"""
        return await self.command_handler.do_check_cmd(did, query, ctrl_panel, **kwargs)

    # 重置计时器
    async def reset_timer_when_answer(self, answer_length, did):
        await self.device_manager.devices[did].reset_timer_when_answer(answer_length)

    def append_running_task(self, task):
        self.running_task.append(task)

    async def cancel_all_tasks(self):
        if len(self.running_task) == 0:
            self.log.info("cancel_all_tasks no task")
            return
        for task in self.running_task:
            self.log.info(f"cancel_all_tasks {task}")
            task.cancel()
        await asyncio.gather(*self.running_task, return_exceptions=True)
        self.running_task = []

    async def is_task_finish(self):
        if len(self.running_task) == 0:
            return True
        task = self.running_task[0]
        if task and task.done():
            return True
        return False

    async def check_replay(self, did):
        return await self.device_manager.devices[did].check_replay()

    def did_exist(self, did):
        return did in self.device_manager.devices

    # 播放一个 url
    async def play_url(self, did="", arg1="", **kwargs):
        if not kwargs.get("_keep_platform_queue"):
            self.cancel_platform_queue(did)
        self.log.info(f"手动推送链接：{arg1}")
        url = arg1
        return await self.device_manager.devices[did].group_player_play(
            url,
            kwargs.get("name", ""),
            hide_unmatched=bool(kwargs.get("_keep_platform_queue")),
            qq_numeric_id=kwargs.get("qq_numeric_id", ""),
            song_title=kwargs.get("song_title"),
            song_artist=kwargs.get("song_artist"),
            cross_qq=kwargs.get("cross_qq", False),
        )

    # 口令:单曲循环
    async def set_play_type_one(self, did="", **kwargs):
        await self.set_play_type(did, PLAY_TYPE_ONE)

    # 口令:全部循环
    async def set_play_type_all(self, did="", **kwargs):
        await self.set_play_type(did, PLAY_TYPE_ALL)

    # 口令:随机播放
    async def set_play_type_rnd(self, did="", **kwargs):
        await self.set_play_type(did, PLAY_TYPE_RND)

    # 口令:单曲播放
    async def set_play_type_sin(self, did="", **kwargs):
        await self.set_play_type(did, PLAY_TYPE_SIN)

    # 口令:顺序播放
    async def set_play_type_seq(self, did="", **kwargs):
        await self.set_play_type(did, PLAY_TYPE_SEQ)

    async def set_play_type(self, did="", play_type=PLAY_TYPE_RND, dotts=True):
        if did in self._platform_queues:
            modes = {
                PLAY_TYPE_ONE: "one",
                PLAY_TYPE_ALL: "all",
                PLAY_TYPE_RND: "random",
                PLAY_TYPE_SIN: "one",
                PLAY_TYPE_SEQ: "all",
            }
            await self.platform_control(did, "mode", modes[play_type])
            return
        raise ValueError("请先选择在线歌曲或歌单播放")

    # 口令:刷新列表
    async def gen_music_list(self, **kwargs):
        self.music_library.gen_all_music_list()
        self.update_all_playlist()
        self.log.info("gen_music_list ok")

    # 更新网络歌单
    async def refresh_web_music_list(self, **kwargs):
        url = self.config.music_list_url
        if url:
            self.log.debug(f"refresh_web_music_list begin url:{url}")
            content = await downloadfile(url)
            self.config.music_list_json = content
            # 配置文件落地
            self.save_cur_config()
            self.log.debug(f"refresh_web_music_list url:{url} content:{content}")
        self.log.info(f"refresh_web_music_list ok {url}")

    # 口令:删除歌曲
    async def cmd_del_music(self, did="", arg1="", **kwargs):
        if not self.config.enable_cmd_del_music:
            await self.do_tts(did, "语音删除歌曲功能未开启")
            return
        self.log.info(f"cmd_del_music {arg1}")
        name = arg1
        if len(name) == 0:
            name = self.playingmusic(did)
        await self.del_music(name)

    async def del_music(self, name):
        filename = self.music_library.get_filename(name)
        if filename == "":
            self.log.info(f"${name} not exist")
            return
        try:
            os.remove(filename)
            self.log.info(f"del ${filename} success")
        except OSError:
            self.log.error(f"del ${filename} failed")
        # 重新生成音乐列表
        self.music_library.gen_all_music_list()
        self.update_all_playlist()

    # ===========================在线搜索函数================================

    def default_url(self, name="silence.mp3"):
        """委托给 online_music_service"""
        return self.online_music_service.default_url(name)

    # 在线获取歌曲列表（委托给 online_music_service）
    async def get_music_list_online(
        self, plugin="all", keyword="", page=1, limit=20, **kwargs
    ):
        """委托给 online_music_service"""
        return await self.online_music_service.get_music_list_online(
            plugin, keyword, page, limit, **kwargs
        )

    # 在线获取歌单列表
    async def get_playlist_online(
        self, plugin="all", keyword="", page=1, limit=20, **kwargs
    ):
        """委托给 online_music_service"""
        return await self.online_music_service.get_playlist_online(
            plugin, keyword, page, limit, **kwargs
        )

    # 在线获取歌单内部歌曲详情
    async def get_playlist_detail_online(self, id, plugin, api_type, **kwargs):
        """委托给 online_music_service"""
        return await self.online_music_service.get_playlist_detail_online(
            id=id, plugin=plugin, api_type=api_type, **kwargs
        )

    @staticmethod
    async def get_real_url_of_openapi(url: str, timeout: int = 10) -> str:
        """委托给 OnlineMusicService 的静态方法"""
        return await OnlineMusicService.get_real_url_of_openapi(url, timeout)

    # 调用MusicFree插件获取歌曲列表（委托给 online_music_service）
    async def get_music_list_mf(
        self, plugin="all", keyword="", artist="", page=1, limit=20, **kwargs
    ):
        """委托给 online_music_service"""
        return await self.online_music_service.get_music_list_mf(
            plugin, keyword, artist, page, limit, **kwargs
        )

    # 调用MusicFree插件获取歌词（委托给 online_music_service）
    async def get_media_lyric(self, music_item):
        """委托给 online_music_service"""
        return await self.online_music_service.get_media_lyric(music_item)

    # 在线搜索歌手，添加歌手歌单并播放
    async def search_singer_play(self, did, search_key, name):
        """委托给 online_music_service"""
        return await self.online_music_service.search_singer_play(did, search_key, name)

    # 追加歌手歌曲
    async def add_singer_song(self, list_name, name):
        """委托给 online_music_service"""
        return await self.online_music_service.add_singer_song(list_name, name)

    async def platform_playlist_play(
        self, did="", provider="", playlist_id="", playlist_name="", song_id=""
    ):
        """Play an online playlist as a URL-only queue; audio is never stored locally."""
        prefetch = None
        if provider == "qq" and did in self.device_manager.devices:
            prefetch = asyncio.create_task(
                get_playlist_tracks(
                    provider, str(playlist_id), self.device_manager.devices[did]
                )
            )
        try:
            result = await platform_music_service.playlist_detail(provider, playlist_id)
        except BaseException:
            if prefetch:
                prefetch.cancel()
            raise
        songs = result.get("data", [])
        if not songs:
            if prefetch:
                prefetch.cancel()
            raise RuntimeError("歌单没有可播放歌曲")
        for song in songs:
            song["source_playlist_id"] = str(playlist_id)
        start_index = 0
        if song_id:
            start_index = next(
                (i for i, song in enumerate(songs) if str(song.get("id")) == song_id),
                -1,
            )
            if start_index < 0:
                if prefetch:
                    prefetch.cancel()
                raise ValueError("歌曲已不在歌单中，请刷新歌单")
        if prefetch and len(songs) > 1:
            songs[0]["_playlist_tracks_task"] = prefetch
        elif prefetch:
            prefetch.cancel()
        return await self.platform_play_songs(
            did, provider, songs, playlist_name, start_index
        )

    def _platform_mode_path(self):
        return os.path.join(self.config.conf_path, "platform-play-modes.json")

    def _platform_saved_mode(self, did):
        try:
            with open(self._platform_mode_path(), encoding="utf-8") as f:
                mode = json.load(f).get(did)
            if mode in ("sequence", "all", "one", "single", "random"):
                return "all" if mode in ("sequence", "single") else mode
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return "all"

    def _platform_remember_mode(self, did, mode):
        try:
            path = self._platform_mode_path()
            try:
                with open(path, encoding="utf-8") as f:
                    modes = json.load(f)
                if not isinstance(modes, dict):
                    modes = {}
            except (OSError, ValueError):
                modes = {}
            modes[did] = mode
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            temp = path + ".tmp"
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(modes, f, ensure_ascii=False)
            os.replace(temp, path)
        except (OSError, AttributeError) as exc:
            self.log.warning("无法保存音箱播放模式：%s", exc)

    async def _platform_detect_mode(self, did, fallback):
        """Prefer the speaker's reported loop mode before replacing its queue."""
        try:
            status = await self.device_manager.devices[did].get_player_status()
            loop_type = status.get("loop_type")
            if loop_type == 0:
                return "one"
            if loop_type == 3:
                return "random"
            if loop_type == 1:
                return "all"
        except Exception as exc:
            self.log.warning("读取音箱播放模式失败：%s", exc)
        return "all" if fallback in ("sequence", "single") else fallback

    async def _platform_apply_mode(self, did, mode):
        """Set the group mode and confirm that the selected speaker changed."""
        modes = {"all": 1, "one": 0, "random": 3}
        if mode not in modes:
            raise ValueError("不支持的播放模式")
        device = self.device_manager.devices[did]
        ids = self.device_manager.get_group_device_id_list(device.group_name)
        if not ids:
            raise RuntimeError("没有可控制的音箱")
        mina = device.auth_manager.mina_service
        results = await asyncio.gather(
            *(mina.player_set_loop(device_id, type=modes[mode]) for device_id in ids),
            return_exceptions=True,
        )
        if not all(self._platform_result_ok(result) for result in results):
            raise RuntimeError("音箱没有接受播放模式")
        for attempt in range(4):
            status = await device.get_player_status()
            if status.get("loop_type") == modes[mode]:
                return
            if attempt < 3:
                await asyncio.sleep(0.5)
        raise RuntimeError("音箱未确认播放模式，请重试")

    async def platform_play_songs(self, did, provider, songs, name="", start_index=0):
        if provider not in ("qq", "netease") or not songs:
            raise ValueError("没有可播放的在线歌曲")
        if not isinstance(start_index, int) or not 0 <= start_index < len(songs):
            raise ValueError("歌曲位置无效")
        previous = self._platform_queues.get(did, {})
        mode = previous.get("mode") or self._platform_saved_mode(did)
        mode = await self._platform_detect_mode(did, mode)
        self._platform_remember_mode(did, mode)
        self.cancel_platform_queue(did)
        self._platform_queues[did] = {
            "provider": provider,
            "songs": songs,
            "index": start_index,
            "name": name,
            "mode": mode,
            "playing": False,
            "stopped": False,
            "elapsed": 0,
            "started": 0,
        }
        if len(songs) > 1:
            return await self._platform_start_native_queue(did)
        if not await self._platform_play_queue_item(did):
            raise RuntimeError("没有可播放的在线歌曲")
        return {"success": True}

    async def _platform_start_native_queue(self, did):
        queue = self._platform_queues[did]
        device = self.device_manager.devices[did]
        ids = self.device_manager.get_group_device_id_list(device.group_name)
        if not ids:
            raise RuntimeError("没有可控制的音箱")
        queue["transitioning"] = True
        try:
            start_index = queue["index"]
            base = f"{self.config.hostname}:{self.config.public_port}"
            _, native_queue = await asyncio.gather(
                platform_music_service.get_play_url(
                    queue["provider"],
                    queue["songs"][start_index]["id"],
                    queue["songs"][start_index],
                ),
                build_native_queue(
                    queue["songs"],
                    device,
                    base,
                    cross_qq=(
                        queue["provider"] == "netease"
                        and get_voice_provider(
                            getattr(self.config, "conf_path", "conf")
                        )
                        == "netease"
                    ),
                ),
            )
            token, audio_ids, sentinel_id, music = native_queue
            if self._platform_queues.get(did) is not queue:
                raise RuntimeError("歌单已被替换")
            queue.update(
                native=True,
                stream_token=token,
                audio_ids=audio_ids,
                sentinel_id=sentinel_id,
            )
            mina = device.auth_manager.mina_service
            try:
                # In shuffle mode the speaker may ignore startaudioid when a
                # replacement queue arrives. Select it in sequential mode first.
                sequential = await asyncio.gather(
                    *(mina.player_set_loop(device_id, type=1) for device_id in ids),
                    return_exceptions=True,
                )
                if not all(self._platform_result_ok(result) for result in sequential):
                    raise RuntimeError("音箱没有确认临时顺序播放模式")
                results = await asyncio.gather(
                    *(
                        mina.ubus_request(
                            device_id,
                            "player_play_music",
                            "mediaplayer",
                            {"startaudioid": audio_ids[start_index], "music": music},
                        )
                        for device_id in ids
                    ),
                    return_exceptions=True,
                )
                if not all(self._platform_result_ok(result) for result in results):
                    raise RuntimeError("音箱没有确认歌单播放请求")
                for attempt in range(12):
                    status = await device.get_player_status()
                    detail = status.get("play_song_detail") or {}
                    if (
                        status.get("status") == 1
                        and str(detail.get("audio_id") or "") == audio_ids[start_index]
                    ):
                        break
                    if attempt < 11:
                        await asyncio.sleep(1)
                else:
                    raise RuntimeError("音箱未确认播放所选歌曲")
            finally:
                loop_results = await asyncio.gather(
                    *(
                        mina.player_set_loop(
                            device_id,
                            type=0
                            if queue["mode"] == "one"
                            else 3
                            if queue["mode"] == "random"
                            else 1,
                        )
                        for device_id in ids
                    ),
                    return_exceptions=True,
                )
                if not all(self._platform_result_ok(result) for result in loop_results):
                    raise RuntimeError("音箱没有确认恢复播放模式")
            self._platform_native_select(queue, start_index, 0)
            queue["last_sync"] = time.monotonic()
            self._platform_queue_tasks[did] = asyncio.create_task(
                self._platform_native_monitor(did, queue)
            )
            return {"success": True}
        except Exception:
            if self._platform_queues.get(did) is queue:
                self.cancel_platform_queue(did)
            raise
        finally:
            queue["transitioning"] = False

    @staticmethod
    def _platform_native_select(queue, index, position):
        song = queue["songs"][index]
        duration = float(song.get("duration") or 0)
        if queue["provider"] == "netease" or duration > 1000:
            duration /= 1000
        queue.update(
            current=song,
            current_index=index,
            index=index + 1,
            duration=max(0, duration),
            elapsed=position,
            started=time.monotonic(),
            playing=True,
            stopped=False,
        )

    async def _platform_native_monitor(self, did, queue):
        try:
            while self._platform_queues.get(did) is queue and not queue.get("stopped"):
                await asyncio.sleep(1.5)
                await self.sync_platform_position(did)
        except asyncio.CancelledError:
            pass

    async def _platform_play_queue_item(self, did):
        queue = self._platform_queues.get(did)
        if not queue or queue.get("transitioning"):
            return False
        queue["transitioning"] = True
        try:
            return await self._platform_play_queue_item_impl(did, queue)
        finally:
            queue["transitioning"] = False

    async def _platform_play_queue_item_impl(self, did, queue):
        songs = queue["songs"]
        while queue["index"] < len(songs):
            song = songs[queue["index"]]
            queue["index"] += 1
            try:
                if (
                    not song.get("title")
                    or not song.get("duration")
                    or (queue["provider"] == "qq" and not song.get("qq_numeric_id"))
                ):
                    try:
                        detail = await platform_music_service.song_detail(
                            queue["provider"], song["id"]
                        )
                        song.update(
                            {key: value for key, value in detail.items() if value}
                        )
                    except Exception as exc:
                        self.log.warning("获取在线歌曲详情失败：%s", exc)
                url = await platform_music_service.get_play_url(
                    queue["provider"], song["id"], song
                )
                original_url = url
                transcode, actual_duration = await inspect_audio(url)
                fill_missing_duration(song, queue["provider"], actual_duration)
                url = self.music_library._get_proxy_url(
                    url, is_radio=False, transcode=transcode
                )
                title = str(song.get("title") or "").strip()
                artist = str(song.get("artist") or "").strip()
                name = f"{title}-{artist}" if artist else title
                results = await self.play_url(
                    did=did,
                    arg1=url,
                    name=name,
                    _keep_platform_queue=True,
                    qq_numeric_id=song.get("qq_numeric_id", ""),
                    song_title=title,
                    song_artist=artist,
                    cross_qq=(
                        queue["provider"] == "netease"
                        and get_voice_provider(
                            getattr(self.config, "conf_path", "conf")
                        )
                        == "netease"
                    ),
                )
                if not results or not any(self._platform_result_ok(r) for r in results):
                    raise RuntimeError("音箱没有确认播放请求")
                queue.setdefault("source_urls", {})[queue["index"] - 1] = original_url
                duration = float(song.get("duration") or 0)
                if queue["provider"] == "netease" or duration > 1000:
                    duration /= 1000
                duration = max(duration, 0)
                queue.update(
                    current=song,
                    current_index=queue["index"] - 1,
                    duration=duration,
                    elapsed=0,
                    started=time.monotonic(),
                    playing=True,
                    stopped=False,
                    last_sync=time.monotonic(),
                )
                if duration:
                    task = asyncio.create_task(
                        self._platform_queue_wait(did, max(0, duration - 0.5))
                    )
                    self._platform_queue_tasks[did] = task
                return True
            except Exception as exc:
                self.log.warning(
                    "在线歌单歌曲无法播放，跳过 %s：%s", song.get("title"), exc
                )
        self._platform_queue_tasks.pop(did, None)
        queue.update(playing=False, stopped=True)
        return False

    async def _platform_queue_wait(self, did, seconds):
        try:
            await asyncio.sleep(seconds)
            queue = self._platform_queues.get(did)
            if not queue or not queue.get("playing"):
                return
            # Stop the speaker's one-item native loop before resolving the next
            # stream. The actual online queue and its mode are managed here.
            queue["transitioning"] = True
            try:
                await self._platform_transport(did, "pause")
            except Exception as exc:
                self.log.warning("切歌前暂停音箱失败：%s", exc)
            finally:
                queue["transitioning"] = False
            if self._platform_queues.get(did) is not queue:
                return
            mode = queue.get("mode", "sequence")
            if mode == "one":
                queue["index"] = queue["current_index"]
            elif mode == "single":
                queue.update(playing=False, stopped=True)
                return
            elif mode == "random":
                choices = [
                    i for i in range(len(queue["songs"])) if i != queue["current_index"]
                ]
                queue["index"] = random.choice(choices) if choices else 0
            elif mode == "all" and queue["index"] >= len(queue["songs"]):
                queue["index"] = 0
            await self._platform_play_queue_item(did)
        except asyncio.CancelledError:
            return
        finally:
            if self._platform_queue_tasks.get(did) is asyncio.current_task():
                self._platform_queue_tasks.pop(did, None)

    def cancel_platform_queue(self, did):
        task = self._platform_queue_tasks.pop(did, None)
        if task:
            task.cancel()
        self._platform_queues.pop(did, None)

    def platform_playback_status(self, did):
        queue = self._platform_queues.get(did)
        if not queue:
            return {
                "active": False,
                "playing": False,
                "mode": "all",
                "offset": 0,
                "duration": 0,
                "title": "",
                "original_url": "",
            }
        elapsed = queue.get("elapsed", 0)
        if queue.get("playing"):
            elapsed += max(0, time.monotonic() - queue["started"])
        song = queue.get("current") or {}
        return {
            "active": True,
            "playing": queue.get("playing", False),
            "stopped": queue.get("stopped", False),
            "transitioning": queue.get("transitioning", False),
            "transition_action": queue.get("transition_action", ""),
            "mode": queue.get("mode", "all"),
            "provider": queue["provider"],
            "title": song.get("title", ""),
            "artist": song.get("artist", ""),
            "original_url": (
                queue.get("source_urls", {}).get(queue.get("current_index"), "")
                if not queue.get("stopped")
                and (
                    not queue.get("transitioning")
                    or queue.get("transition_action") in ("seek", "mode", "toggle")
                )
                else ""
            ),
            "playlist": queue.get("name", ""),
            "offset": min(elapsed, queue.get("duration", 0)),
            "duration": queue.get("duration", 0),
        }

    async def sync_platform_position(self, did):
        queue = self._platform_queues.get(did)
        if queue and queue.get("native"):
            return await self._sync_platform_native_position(did, queue)
        if (
            not queue
            or queue.get("stopped")
            or queue.get("syncing")
            or queue.get("transitioning")
        ):
            return
        now = time.monotonic()
        if now - queue.get("last_sync", 0) < 5:
            return
        queue.update(syncing=True, last_sync=now)
        song = queue.get("current")
        try:
            status = await self.device_manager.devices[did].get_player_status()
            detail = status.get("play_song_detail") or {}
            position = detail.get("position") if isinstance(detail, dict) else None
            actual_duration = (
                detail.get("duration") if isinstance(detail, dict) else None
            )
            if (
                self._platform_queues.get(did) is not queue
                or queue.get("current") is not song
                or queue.get("last_sync") != now
                or queue.get("transitioning")
            ):
                return
            reported = status.get("status")
            if (
                not queue.get("duration")
                and isinstance(actual_duration, (int, float))
                and actual_duration > 0
            ):
                queue["duration"] = actual_duration / 1000
                if queue.get("playing") and did not in self._platform_queue_tasks:
                    self._platform_queue_tasks[did] = asyncio.create_task(
                        self._platform_queue_wait(
                            did,
                            max(0, queue["duration"] - queue.get("elapsed", 0) - 0.5),
                        )
                    )
            old_offset = self.platform_playback_status(did)["offset"]
            if (
                queue.get("playing")
                and queue.get("duration", 0) > 0
                and old_offset >= queue["duration"] - 3
                and (
                    reported == 0
                    or (isinstance(position, (int, float)) and position < 10000)
                )
            ):
                return
            if (
                isinstance(position, (int, float))
                and 0 <= position / 1000 <= queue.get("duration", 0) + 5
            ):
                queue.update(elapsed=position / 1000, started=time.monotonic())
            if reported == 2 and queue.get("playing"):
                if not isinstance(position, (int, float)):
                    queue["elapsed"] = old_offset
                queue["playing"] = False
                task = self._platform_queue_tasks.pop(did, None)
                if task:
                    task.cancel()
            elif reported == 1 and not queue.get("playing"):
                queue.update(playing=True, started=time.monotonic())
                self._platform_queue_tasks[did] = asyncio.create_task(
                    self._platform_queue_wait(
                        did, max(0, queue["duration"] - queue["elapsed"] - 0.5)
                    )
                )
            elif (
                queue.get("playing")
                and isinstance(position, (int, float))
                and abs(old_offset - position / 1000) > 4
            ):
                task = self._platform_queue_tasks.pop(did, None)
                if task:
                    task.cancel()
                self._platform_queue_tasks[did] = asyncio.create_task(
                    self._platform_queue_wait(
                        did, max(0, queue["duration"] - queue["elapsed"] - 0.5)
                    )
                )
        except Exception as exc:
            self.log.warning("读取音箱播放进度失败：%s", exc)
        finally:
            queue["syncing"] = False

    async def _sync_platform_native_position(self, did, queue):
        if queue.get("stopped") or queue.get("syncing") or queue.get("transitioning"):
            return
        now = time.monotonic()
        if now - queue.get("last_sync", 0) < 1.5:
            return
        queue.update(syncing=True, last_sync=now)
        try:
            status = await self.device_manager.devices[did].get_player_status()
            if (
                self._platform_queues.get(did) is not queue
                or queue.get("transitioning")
                or queue.get("stopped")
                or queue.get("last_sync") != now
            ):
                return
            detail = status.get("play_song_detail") or {}
            audio_id = str(detail.get("audio_id") or "")
            pos = detail.get("position")
            if not audio_id or not isinstance(pos, (int, float)):
                return
            if audio_id == queue.get("sentinel_id"):
                if queue.get("mode") in ("all", "random"):
                    await self._platform_native_operation(did, "next")
                else:
                    await self._platform_transport(did, "pause")
                    queue.update(playing=False, stopped=True, at_sentinel=True)
                return
            position = max(0, pos / 1000)
            current = queue["current_index"]
            ids = queue["audio_ids"]
            possible = [i for i, value in enumerate(ids) if value == audio_id]
            if not possible:
                return
            estimated = self.platform_playback_status(did)["offset"]
            near_end = queue.get("duration", 0) and estimated >= queue["duration"] - 8
            reset = position < 5 and estimated > 10
            if audio_id != ids[current]:
                after = [i for i in possible if i > current]
                index = after[0] if after else possible[0]
            elif (
                reset and near_end and len(possible) > 1 and queue.get("mode") != "one"
            ):
                after = [i for i in possible if i > current]
                index = after[0] if after else possible[0]
            else:
                index = current
            if index != current:
                if queue.get("mode") == "single":
                    await self._platform_transport(did, "pause")
                    queue.update(playing=False, stopped=True)
                    return
                self._platform_native_select(queue, index, position)
            else:
                queue.update(elapsed=position, started=time.monotonic())
            actual_duration = detail.get("duration")
            if isinstance(actual_duration, (int, float)) and actual_duration > 0:
                queue["duration"] = actual_duration / 1000
            if status.get("status") == 2:
                queue["playing"] = False
            elif status.get("status") == 1:
                queue["playing"] = True
        except Exception as exc:
            self.log.warning("读取音箱歌单播放状态失败：%s", type(exc).__name__)
        finally:
            queue["syncing"] = False

    async def _platform_native_operation(self, did, action):
        device = self.device_manager.devices[did]
        ids = self.device_manager.get_group_device_id_list(device.group_name)
        mina = device.auth_manager.mina_service
        results = await asyncio.gather(
            *(
                mina.ubus_request(
                    device_id,
                    "player_play_operation",
                    "mediaplayer",
                    {"action": action, "media": "app_ios"},
                )
                for device_id in ids
            ),
            return_exceptions=True,
        )
        if not ids or not all(self._platform_result_ok(result) for result in results):
            raise RuntimeError("音箱没有确认播放控制命令")

    @staticmethod
    def _platform_result_ok(result):
        if not isinstance(result, dict) or result.get("code", 0) != 0:
            return False
        data = result.get("data")
        return not isinstance(data, dict) or data.get("code", 0) == 0

    async def _platform_transport(self, did, action):
        device = self.device_manager.devices[did]
        ids = self.device_manager.get_group_device_id_list(device.group_name)
        if not ids:
            raise RuntimeError("没有可控制的音箱")
        method = getattr(device.auth_manager.mina_service, "player_" + action)
        results = await asyncio.gather(
            *(method(device_id) for device_id in ids), return_exceptions=True
        )
        if not all(self._platform_result_ok(r) for r in results):
            raise RuntimeError("音箱没有确认播放控制命令")

    async def _platform_seek(self, did, queue, position):
        if queue.get("stopped") or not queue.get("current"):
            raise ValueError("请先播放在线歌曲")
        try:
            target = float(position)
        except (TypeError, ValueError):
            raise ValueError("播放位置无效") from None
        if not math.isfinite(target) or not 0 <= target <= queue.get("duration", 0):
            raise ValueError("播放位置超出歌曲范围")

        device = self.device_manager.devices[did]
        ids = self.device_manager.get_group_device_id_list(device.group_name)
        if not ids:
            raise RuntimeError("没有可控制的音箱")
        before = await device.get_player_status()
        was_playing = (
            before["status"] == 1
            if before.get("status") in (1, 2)
            else bool(queue.get("playing"))
        )
        queue["playing"] = was_playing
        old_task = None
        if not queue.get("native"):
            old_task = self._platform_queue_tasks.pop(did, None)
            if old_task:
                old_task.cancel()
        try:
            try:
                results = await asyncio.gather(
                    *(
                        device.auth_manager.mina_service.ubus_request(
                            device_id,
                            "player_set_positon",
                            "mediaplayer",
                            {"position": round(target * 1000), "media": "app_ios"},
                        )
                        for device_id in ids
                    ),
                    return_exceptions=True,
                )
                if not all(self._platform_result_ok(r) for r in results):
                    raise RuntimeError("音箱未接受进度跳转")
            finally:
                # Some speakers resume on seek even if they were paused.
                if not was_playing and self._platform_queues.get(did) is queue:
                    await self._platform_transport(did, "pause")

            await asyncio.sleep(1)
            if self._platform_queues.get(did) is not queue:
                raise RuntimeError("当前歌曲已切换，请重试")
            status = await device.get_player_status()
            if not was_playing and status.get("status") != 2:
                await self._platform_transport(did, "pause")
                await asyncio.sleep(0.5)
                status = await device.get_player_status()
                if status.get("status") != 2:
                    raise RuntimeError("无法确认音箱保持暂停")
            if was_playing and status.get("status") == 2:
                await self._platform_transport(did, "play")
            detail = status.get("play_song_detail") or {}
            actual = detail.get("position") if isinstance(detail, dict) else None
            if not isinstance(actual, (int, float)) or abs(actual / 1000 - target) > 8:
                raise RuntimeError("无法确认音箱已跳转到指定位置")
            queue.update(
                elapsed=actual / 1000,
                started=time.monotonic(),
                last_sync=time.monotonic(),
                playing=was_playing,
            )
        finally:
            if (
                not queue.get("native")
                and was_playing
                and self._platform_queues.get(did) is queue
                and not queue.get("stopped")
            ):
                remaining = max(
                    0,
                    queue.get("duration", 0)
                    - self.platform_playback_status(did)["offset"]
                    - 0.5,
                )
                self._platform_queue_tasks[did] = asyncio.create_task(
                    self._platform_queue_wait(did, remaining)
                )

    async def platform_control(self, did, action, mode=None, position=None):
        queue = self._platform_queues.get(did)
        if not queue and action == "mode":
            await self._platform_apply_mode(did, mode)
            self._platform_remember_mode(did, mode)
            return {"success": True, **self.platform_playback_status(did), "mode": mode}
        if not queue:
            raise ValueError("请先选择在线歌曲或歌单播放")
        if queue.get("transitioning"):
            raise ValueError("正在切换歌曲，请稍候")
        if queue.get("native"):
            queue["transitioning"] = True
            queue["transition_action"] = action
            if action == "mode":
                queue["mode_revision"] = queue.get("mode_revision", 0) + 1
            try:
                return await self._platform_native_control(
                    did, queue, action, mode, position
                )
            finally:
                queue["transitioning"] = False
                queue.pop("transition_action", None)
        if action == "mode":
            queue.update(transitioning=True, transition_action="mode")
            queue["mode_revision"] = queue.get("mode_revision", 0) + 1
            try:
                await self._platform_apply_mode(did, mode)
                queue["mode"] = mode
                self._platform_remember_mode(did, mode)
                queue["last_sync"] = time.monotonic()
            finally:
                queue["transitioning"] = False
                queue.pop("transition_action", None)
        elif action == "seek":
            queue.update(transitioning=True, transition_action="seek")
            try:
                await self._platform_seek(did, queue, position)
            finally:
                queue["transitioning"] = False
                queue.pop("transition_action", None)
        elif action == "toggle":
            if queue.get("playing"):
                await self._platform_transport(did, "pause")
                queue["elapsed"] = self.platform_playback_status(did)["offset"]
                queue["playing"] = False
                queue["last_sync"] = time.monotonic()
                task = self._platform_queue_tasks.pop(did, None)
                if task:
                    task.cancel()
            elif queue.get("stopped"):
                queue["index"] = queue.get("current_index", 0)
                await self._platform_play_queue_item(did)
            else:
                await self._platform_transport(did, "play")
                queue.update(
                    playing=True, started=time.monotonic(), last_sync=time.monotonic()
                )
                remaining = max(0, queue.get("duration", 0) - queue.get("elapsed", 0))
                self._platform_queue_tasks[did] = asyncio.create_task(
                    self._platform_queue_wait(did, max(0, remaining - 0.5))
                )
        elif action in ("next", "previous"):
            task = self._platform_queue_tasks.pop(did, None)
            if task:
                task.cancel()
            if action == "previous":
                queue["index"] = max(0, queue.get("current_index", 0) - 1)
            elif queue["index"] >= len(queue["songs"]) and queue["mode"] == "all":
                queue["index"] = 0
            await self._platform_play_queue_item(did)
        elif action == "stop":
            await self._platform_transport(did, "pause")
            task = self._platform_queue_tasks.pop(did, None)
            if task:
                task.cancel()
            queue.update(playing=False, stopped=True, elapsed=0)
        else:
            raise ValueError("不支持的播放控制命令")
        return {"success": True, **self.platform_playback_status(did)}

    async def _platform_native_control(self, did, queue, action, mode, position):
        device = self.device_manager.devices[did]
        ids = self.device_manager.get_group_device_id_list(device.group_name)
        if not ids:
            raise RuntimeError("没有可控制的音箱")
        mina = device.auth_manager.mina_service

        async def send(method, payload):
            results = await asyncio.gather(
                *(
                    mina.ubus_request(device_id, method, "mediaplayer", payload)
                    for device_id in ids
                ),
                return_exceptions=True,
            )
            if not all(self._platform_result_ok(result) for result in results):
                raise RuntimeError("音箱没有确认播放控制命令")

        if action == "mode":
            await self._platform_apply_mode(did, mode)
            queue["mode"] = mode
            self._platform_remember_mode(did, mode)
            queue["last_sync"] = time.monotonic()
        elif action == "seek":
            await self._platform_seek(did, queue, position)
        elif action == "toggle":
            if queue.get("playing"):
                await self._platform_transport(did, "pause")
                queue.update(
                    elapsed=self.platform_playback_status(did)["offset"], playing=False
                )
            else:
                if queue.get("stopped"):
                    if queue.pop("at_sentinel", False):
                        await self._platform_native_operation(did, "prev")
                        await asyncio.sleep(1)
                    await send(
                        "player_set_positon", {"position": 0, "media": "app_ios"}
                    )
                    queue.update(elapsed=0, stopped=False)
                    old_task = self._platform_queue_tasks.pop(did, None)
                    if old_task:
                        old_task.cancel()
                    self._platform_queue_tasks[did] = asyncio.create_task(
                        self._platform_native_monitor(did, queue)
                    )
                await self._platform_transport(did, "play")
                queue.update(playing=True, started=time.monotonic())
            queue["last_sync"] = time.monotonic()
        elif action in ("next", "previous"):
            was_stopped = queue.get("stopped")
            at_sentinel = queue.pop("at_sentinel", False)
            await send(
                "player_play_operation",
                {"action": "next" if action == "next" else "prev", "media": "app_ios"},
            )
            target = (
                (0 if action == "next" else len(queue["songs"]) - 1)
                if at_sentinel
                else queue["current_index"] + (1 if action == "next" else -1)
            )
            if 0 <= target < len(queue["songs"]):
                self._platform_native_select(queue, target, 0)
            if was_stopped:
                queue.update(stopped=False, playing=True)
                old_task = self._platform_queue_tasks.pop(did, None)
                if old_task:
                    old_task.cancel()
                self._platform_queue_tasks[did] = asyncio.create_task(
                    self._platform_native_monitor(did, queue)
                )
            queue["last_sync"] = time.monotonic()
        elif action == "stop":
            await self._platform_transport(did, "pause")
            old_task = self._platform_queue_tasks.pop(did, None)
            if old_task:
                old_task.cancel()
            queue.update(playing=False, stopped=True, elapsed=0)
        else:
            raise ValueError("不支持的播放控制命令")
        return {"success": True, **self.platform_playback_status(did)}

    def _voice_provider_and_keyword(self, value):
        keyword = str(value or "").strip()
        for prefix, provider in (
            ("网易云音乐", "netease"),
            ("网易云", "netease"),
            ("QQ音乐", "qq"),
            ("qq音乐", "qq"),
        ):
            if keyword.startswith(prefix):
                return (provider,), keyword[len(prefix) :].strip()
        preferred = get_voice_provider(self.config.conf_path)
        alternate = "netease" if preferred == "qq" else "qq"
        return (preferred, alternate), keyword

    async def platform_voice_playlist_play(self, did="", arg1="", **kwargs):
        providers, keyword = self._voice_provider_and_keyword(arg1)
        if not keyword:
            return await self.handle_fatal_error(did, "没有听清歌单名称。")
        for provider in providers:
            try:
                playlists = (await platform_music_service.list_playlists(provider)).get(
                    "data", []
                )
                matched = next(
                    (p for p in playlists if keyword.lower() in p["name"].lower()), None
                )
                if not matched:
                    continue
                await self.platform_playlist_play(
                    did, provider, matched["id"], matched["name"]
                )
                return {"success": True, "provider": provider, "playlist": matched}
            except Exception as exc:
                self.log.warning("%s 在线歌单播放失败：%s", provider, exc)
        return await self.handle_fatal_error(
            did, f"没有找到可播放的歌单《{keyword}》。"
        )

    async def platform_daily_play(self, did="", **kwargs):
        try:
            songs = await platform_music_service.daily_recommendations()
            for song in songs:
                song["_daily_recommendation"] = True
            return await self.platform_play_songs(
                did, "netease", songs, "网易云每日推荐"
            )
        except Exception as exc:
            self.log.warning("网易云每日推荐播放失败：%s", exc)
            return await self.handle_fatal_error(
                did, "网易云每日推荐暂时无法播放，请检查登录状态。"
            )

    async def platform_voice_artist_play(self, did="", arg1="", **kwargs):
        providers, keyword = self._voice_provider_and_keyword(arg1)
        for provider in providers:
            try:
                result = await platform_music_service.search(
                    provider, keyword, page=1, limit=20
                )
                songs = [
                    song
                    for song in result.get("data", [])
                    if keyword.casefold() in str(song.get("artist", "")).casefold()
                ]
                if songs:
                    return await self.platform_play_songs(did, provider, songs, keyword)
            except Exception as exc:
                self.log.warning("%s 歌手歌曲播放失败：%s", provider, exc)
        return await self.handle_fatal_error(
            did, f"没有找到歌手《{keyword}》的可播放歌曲。"
        )

    # 自然语音点歌：按用户设置的平台顺序搜索。
    async def platform_voice_play(self, did="", arg1="", **kwargs):
        providers, keyword = self._voice_provider_and_keyword(arg1)
        self.cancel_platform_queue(did)
        if not keyword:
            return await self.handle_fatal_error(did, "没有听清歌曲名称，请再说一次。")

        for provider in providers:
            try:
                parts = voice_song_parts(keyword)
                queries = [keyword]
                if parts:
                    singer, title = parts
                    queries.append(f"{singer} {title}")
                songs = []
                for query in queries:
                    try:
                        result = await platform_music_service.search(
                            provider, query, page=1, limit=20
                        )
                    except Exception as exc:
                        self.log.warning(
                            "%s 搜索失败：%s", provider, type(exc).__name__
                        )
                        continue
                    songs = voice_song_matches(
                        keyword,
                        result.get("data", []) if isinstance(result, dict) else [],
                    )
                    if songs:
                        break
                if not songs:
                    self.log.info("%s 未搜索到歌曲：%s", provider, keyword)
                    continue

                # 尝试前几条匹配结果，避免第一条无版权/无播放地址时直接失败。
                for song in songs[:5]:
                    song_id = str(song.get("id", "")).strip()
                    if not song_id:
                        continue
                    try:
                        await self.platform_play_songs(did, provider, [song])
                        self.log.info(
                            "语音点歌成功 provider=%s title=%s artist=%s",
                            provider,
                            song.get("title", ""),
                            song.get("artist", ""),
                        )
                        return {"success": True, "provider": provider, "song": song}
                    except Exception as exc:
                        self.log.info(
                            "%s 歌曲不可播放，尝试下一条：%s (%s)",
                            provider,
                            song.get("title", keyword),
                            exc,
                        )
            except Exception as exc:
                self.log.warning("%s 语音点歌失败：%s", provider, exc)

        return await self.handle_fatal_error(
            did, f"QQ 音乐和网易云音乐都没有找到可播放的《{keyword}》。"
        )

    # 在线搜索搜索最符合的一首歌并播放
    async def search_top_one_play(self, did, search_key, name):
        """委托给 online_music_service"""
        return await self.online_music_service.search_top_one_play(
            did, search_key, name
        )

    # 口令:在线播放：在线搜索、播放
    async def online_play(self, did="", arg1="", **kwargs):
        """委托给 online_music_service"""
        return await self.online_music_service.online_play(did, arg1, **kwargs)

    # 口令：搜索歌单
    async def online_playlist_play(self, did="", arg1="", **kwargs):
        """委托给 online_music_service"""
        return await self.online_music_service.online_playlist_play(did, arg1, **kwargs)

    # 口令:播放歌手：在线搜索歌手并存为列表播放
    async def singer_play(self, did="", arg1="", **kwargs):
        """委托给 online_music_service"""
        return await self.online_music_service.singer_play(did, arg1, **kwargs)

    # 处理推送的歌单并播放
    async def push_music_list_play(self, did, song_list, list_name):
        """委托给 online_music_service"""
        return await self.online_music_service.push_music_list_play(
            did, song_list, list_name
        )

    async def download_plugin_audio(self, url: str, save_path: str) -> bool:
        """提供给插件或外部调用的独立流式音频下载接口"""
        try:
            # 独立开个 session，防止影响全局连接池
            async with aiohttp.ClientSession() as session:
                return await download_plugin_audio(session, url, save_path)
        except Exception as e:
            self.log.error(f"XiaoMusic.download_plugin_audio failed: {e}")
            return False

    # ===========================================================

    def _find_real_music_list_name(self, list_name):
        """模糊搜索播放列表名称（委托给 music_library）"""
        return self.music_library.find_real_music_list_name(list_name)

    # 口令:播放歌单
    async def play_music_list(self, did="", arg1="", **kwargs):
        parts = arg1.split("|")
        list_name = parts[0]

        music_name = ""
        if len(parts) > 1:
            music_name = parts[1]
        return await self.do_play_music_list(did, list_name, music_name)

    async def do_play_music_list(self, did, list_name, music_name=""):
        # 查找并获取真实的音乐列表名称
        list_name = self._find_real_music_list_name(list_name)
        # 检查音乐列表是否存在，如果不存在则进行语音提示并返回
        if list_name not in self.music_library.music_list:
            await self.do_tts(did, f"播放列表{list_name}不存在")
            return

        # 调用设备播放音乐列表的方法
        await self.device_manager.devices[did].play_music_list(list_name, music_name)

    # 口令:播放列表第
    async def play_music_list_index(self, did="", arg1="", **kwargs):
        patternarg = r"^([零一二三四五六七八九十百千万亿]+)个(.*)"
        # 匹配参数
        matcharg = re.match(patternarg, arg1)
        if not matcharg:
            return await self.play_music_list(did, arg1)

        chinese_index = matcharg.groups()[0]
        list_name = matcharg.groups()[1]
        list_name = self._find_real_music_list_name(list_name)
        if list_name not in self.music_library.music_list:
            await self.do_tts(did, f"播放列表{list_name}不存在")
            return

        index = chinese_to_number(chinese_index)
        play_list = self.music_library.music_list[list_name]
        if 0 <= index - 1 < len(play_list):
            music_name = play_list[index - 1]
            self.log.info(f"即将播放 ${arg1} 里的第 ${index} 个: ${music_name}")
            await self.device_manager.devices[did].play_music_list(
                list_name, music_name
            )
            return
        await self.do_tts(did, f"播放列表{list_name}中找不到第${index}个")

    # 口令:选择第几个
    async def select_index(self, did="", arg1="", **kwargs):
        patternarg = r"^第?([零一二三四五六七八九十百千万亿]+)[个首条集]$"
        matcharg = re.match(patternarg, arg1)
        if not matcharg:
            return

        chinese_index = matcharg.groups()[0]
        index = chinese_to_number(chinese_index)

        device = self.device_manager.devices.get(did)
        if not device:
            self.log.warning(f"设备 did:{did} 不存在")
            return

        await device.handle_selection(index)

    # 口令:播放歌曲
    async def play(self, did="", arg1="", **kwargs):
        parts = arg1.split("|")
        search_key = parts[0]
        name = parts[1] if len(parts) > 1 else search_key
        if not name:
            name = search_key

        # 语音播放会根据歌曲匹配更新当前播放列表
        return await self.do_play(did, name, search_key)

    # 网页面板搜索播放
    async def do_play(self, did, name, search_key=""):
        return await self.device_manager.devices[did].play(name, search_key)

    # 口令:播放本地歌曲
    async def playlocal(self, did="", arg1="", **kwargs):
        return await self.device_manager.devices[did].playlocal(arg1)

    # 口令:下一首
    async def play_next(self, did="", **kwargs):
        return await self.platform_control(did, "next")

    # 口令:上一首
    async def play_prev(self, did="", **kwargs):
        return await self.platform_control(did, "previous")

    # 口令:停止
    async def stop(self, did="", arg1="", **kwargs):
        self.cancel_platform_queue(did)
        return await self.device_manager.devices[did].stop(arg1=arg1)

    # 口令:分钟后关机
    async def stop_after_minute(self, did="", arg1=0, **kwargs):
        try:
            # 尝试阿拉伯数字转换中文数字
            minute = int(arg1)
        except (KeyError, ValueError):
            # 如果阿拉伯数字转换失败，尝试中文数字
            minute = chinese_to_number(str(arg1))
        return await self.device_manager.devices[did].stop_after_minute(minute)

    # 口令:加入收藏,收藏歌曲
    async def add_to_favorites(self, did="", arg1="", **kwargs):
        name = arg1 if arg1 else self.playingmusic(did)
        self.log.info(f"add_to_favorites {name}")
        if not name:
            self.log.warning("当前没有在播放歌曲，添加歌曲到收藏列表失败")
            return

        self.music_library.play_list_add_music("收藏", [name])

    # 口令:取消收藏
    async def del_from_favorites(self, did="", arg1="", **kwargs):
        name = arg1 if arg1 else self.playingmusic(did)
        self.log.info(f"del_from_favorites {name}")
        if not name:
            self.log.warning("当前没有在播放歌曲，从收藏列表中移除失败")
            return

        self.music_library.play_list_del_music("收藏", [name])

    # 更新每个设备的歌单
    def update_all_playlist(self):
        """更新每个设备的歌单"""
        for device in self.device_manager.devices.values():
            device.update_playlist()

    # 获取音量
    async def get_volume(self, did="", **kwargs):
        return await self.device_manager.devices[did].get_volume()

    # 获取完整播放状态
    async def get_player_status(self, did="", **kwargs):
        return await self.device_manager.devices[did].get_player_status()

    # 设置音量
    async def set_volume(self, did="", arg1=0, **kwargs):
        if did not in self.device_manager.devices:
            self.log.info(f"设备 did:{did} 不存在, 不能设置音量")
            return
        volume = int(arg1)
        return await self.device_manager.devices[did].set_volume(volume)

    # 获取当前的播放列表
    def get_cur_play_list(self, did):
        return self.device_manager.devices[did].get_cur_play_list()

    # 正在播放中的音乐
    def playingmusic(self, did):
        cur_music = self.device_manager.devices[did].get_cur_music()
        self.log.debug(f"playingmusic. cur_music:{cur_music}")
        return cur_music

    def get_offset_duration(self, did):
        return self.device_manager.devices[did].get_offset_duration()

    # 当前是否正在播放歌曲
    def isplaying(self, did):
        return self.device_manager.devices[did].is_playing

    # 获取当前配置
    def getconfig(self):
        """获取当前配置（委托给 config_manager）"""
        return self.config_manager.get_config()

    # 保存配置并重新启动
    async def saveconfig(self, data):
        """保存配置并重新启动"""
        # 更新配置
        self.update_config_from_setting(data)
        # 配置文件落地
        self.save_cur_config()
        # 重新初始化
        await self.reinit()

    # 把当前配置落地
    def save_cur_config(self):
        """把当前配置落地（委托给 config_manager）"""
        self.config_manager.save_cur_config(self.device_manager.devices)

    def update_config_from_setting(self, data):
        """从设置更新配置"""
        # 委托给 config_manager 更新配置
        self.config_manager.update_config(data)

        # 重新初始化配置相关的属性
        self.init_config()

        debug_config = deepcopy_data_no_sensitive_info(self.config)
        self.log.info(f"update_config_from_setting ok. data:{debug_config}")

        joined_keywords = "/".join(self.config.key_match_order)
        self.log.info(f"语音控制已启动, 用【{joined_keywords}】开头来控制")
        self.log.debug(f"key_word_dict: {self.config.key_word_dict}")

        # 根据新配置控制文件监控
        if self.config.enable_file_watch:
            self.log.info("配置更新：开启目录监控")
            self.start_file_watch()
        else:
            self.log.info("配置更新：关闭目录监控")
            self.stop_file_watch()

        # 重新加载计划任务
        self.crontab.reload_config(self)

    # 重新初始化
    async def reinit(self):
        for handler in self.log.handlers:
            handler.close()
        self.setup_logger()
        await self.auth_manager.init_all_data()
        self.music_library.gen_all_music_list()
        self.update_all_playlist()

        debug_config = deepcopy_data_no_sensitive_info(self.config)
        self.log.info(f"reinit success. data:{debug_config}")

    # 获取所有设备
    async def getalldevices(self, **kwargs):
        device_list = []
        try:
            if self.auth_manager.mina_service is None:
                self.log.warning("[DEVICE] mina_service 为空，尝试强制恢复登录")
                await self.auth_manager.init_all_data(force_login=True)
                if self.auth_manager.mina_service is None:
                    self.log.warning("[DEVICE] 恢复登录后 mina_service 仍为空")
                    return device_list
            device_list = await self.auth_manager.mina_service.device_list()
        except Exception as e:
            self.log.warning(f"[DEVICE] getalldevices 异常: {e}")
            self.log.info("[DEVICE] 强制重新登录后重试获取设备列表")
            await self.auth_manager.init_all_data(force_login=True)
            if self.auth_manager.mina_service is not None:
                try:
                    device_list = await self.auth_manager.mina_service.device_list()
                    self.log.info(
                        f"[DEVICE] 恢复成功，获取到 {len(device_list)} 个设备"
                    )
                except Exception as e2:
                    self.log.warning(f"[DEVICE] 恢复后重试仍然失败: {e2}")
        return device_list

    async def debug_play_by_music_url(self, arg1=None):
        if arg1 is None:
            arg1 = {}
        data = arg1
        device_id = self.config.get_one_device_id()
        self.log.info(f"debug_play_by_music_url: {data} {device_id}")
        return await self.auth_manager.mina_service.ubus_request(
            device_id,
            "player_play_music",
            "mediaplayer",
            data,
        )

    async def exec(self, did="", arg1=None, **kwargs):
        self.auth_manager._cur_did = did
        code = arg1 if arg1 else 'code1("hello")'
        await self.plugin_manager.execute_plugin(code)

    # 此接口用于插件中获取当前设备
    def get_cur_did(self):
        return self.auth_manager._cur_did

    async def do_tts(self, did, value):
        return await self.device_manager.devices[did].do_tts(value)

    async def handle_fatal_error(self, did, tts_msg="小music发生错误，请重试。"):
        """全局异常报错处理：支持 TTS 或 xiaomusic_error.mp3 音效"""
        # 1. 如果开启了 TTS，优先使用语音交互
        if getattr(self.config, "edge_tts_voice", "disable") != "disable":
            self.log.info(f"触发全局 TTS 报错: {tts_msg}")
            await self.do_tts(did, tts_msg)
            return

        # 2. 如果关闭了 TTS，触发 error.mp3 报错音效
        self.log.info("TTS 已关闭，触发全局 xiaomusic_error.mp3 报错音效")
        error_url = self.default_url("xiaomusic_error.mp3")
        # 播放报错音效
        await self.play_url(did, error_url)
        # 在第 3 秒时提前下发 stop，把硬件断流的咔声藏在静音里
        import asyncio

        await asyncio.sleep(3)
        # 停止
        await self.stop(did, "notts")
