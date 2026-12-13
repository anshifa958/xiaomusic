"""命令处理模块

负责语音指令的解析、匹配和路由。
"""

import asyncio
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from xiaomusic.xiaomusic import XiaoMusic
from xiaomusic.config import KEY_WORD_ARG_BEFORE_DICT

if TYPE_CHECKING:
    pass


class CommandHandler:
    """命令处理器

    负责解析用户的语音指令，匹配对应的命令，并路由到相应的处理方法。
    """

    def __init__(self, config, log, xiaomusic_instance: "XiaoMusic"):
        """初始化命令处理器

        Args:
            config: 配置对象
            log: 日志对象
            xiaomusic_instance: XiaoMusic 主类实例，用于调用命令执行方法
        """
        self.config = config
        self.log = log
        self.xiaomusic = xiaomusic_instance
        self.last_cmd = ""

    @staticmethod
    def is_daily_recommendation_request(query):
        text = re.sub(r"^小爱同学[，,。\s]*", "", str(query or "").strip())
        text = re.sub(r"[。！!？?，,\s]+$", "", text)
        return text in {
            "播放",
            "播放音乐",
            "放音乐",
            "播放歌曲",
            "播放一首歌",
            "放歌",
            "放首歌",
            "放一首",
            "来首歌",
            "来一首",
            "来一首歌",
            "来点音乐",
            "播放每日推荐",
            "播放推荐歌曲",
            "播放网易云音乐",
            "放网易云音乐",
        }

    @staticmethod
    def extract_platform_voice_artist_keyword(query):
        text = re.sub(r"^小爱同学[，,。\s]*", "", str(query or "").strip())
        match = re.match(
            r"^(?:请)?(?:播放|放一下|放|来点)\s*(?:歌手\s*(.+?)|(.+?)\s*的(?:歌曲|音乐|歌))\s*[。！!？?，,]*$",
            text,
        )
        if not match:
            return None
        artist = (match.group(1) or match.group(2)).strip()
        return re.sub(r"的(?:歌曲|音乐|歌)$", "", artist).strip()

    @staticmethod
    def extract_platform_voice_play_keyword(query):
        """Extract a song query from a natural voice-play request."""
        text = re.sub(r"^小爱同学[，,。\s]*", "", str(query or "").strip())
        match = re.match(
            r"^(?:请)?(?:给我)?(?:播放|放一下|放一首|放首|来一首|来首|我想听|我要听|想听)\s*(.+?)\s*[。！!？?，,]*$",
            text,
        )
        if not match:
            return None
        keyword = match.group(1).strip()
        for prefix in ("一首", "歌曲", "音乐"):
            if keyword.startswith(prefix) and len(keyword) > len(prefix):
                keyword = keyword[len(prefix) :].strip()
                break
        if not keyword or keyword.startswith(
            ("列表", "歌单", "歌手", "下一首", "上一首", "第")
        ):
            return None
        return keyword

    @staticmethod
    def extract_platform_voice_playlist_keyword(query):
        text = re.sub(r"^小爱同学[，,。\s]*", "", str(query or "").strip())
        patterns = (
            r"^(?:请)?播放((?:(?:网易云音乐|网易云|QQ音乐|qq音乐)\s*)?)(?:我的)?歌单\s*(.+?)\s*[。！!？?，,]*$",
            r"^(?:请)?播放\s*(.+?)\s*歌单[。！!？?，,]*$",
        )
        for pattern in patterns:
            match = re.match(pattern, text)
            if match:
                return "".join(g or "" for g in match.groups()).strip()
        return None

    async def do_check_cmd(self, did="", query="", ctrl_panel=True, **kwargs):
        """检查并执行命令
        这是命令处理的入口方法，负责：
        1. 记录命令
        2. 匹配命令
        3. 执行对应的方法
        4. 处理未匹配的情况

        Args:
            did: 设备ID
            query: 用户查询/命令
            ctrl_panel: 是否来自控制面板
            **kwargs: 其他参数
        """
        self.log.info(f"收到消息:{query} 控制面板:{ctrl_panel} did:{did}")

        # 记录最后一条命令
        self.last_cmd = query

        try:
            device = self.xiaomusic.device_manager.devices[did]
            # 自然语音点歌优先走 QQ 音乐，无法播放时回退网易云。
            # 控制面板命令仍保持原有行为。
            daily = not ctrl_panel and self.is_daily_recommendation_request(query)
            voice_playlist = (
                self.extract_platform_voice_playlist_keyword(query)
                if not ctrl_panel
                else None
            )
            voice_artist = (
                self.extract_platform_voice_artist_keyword(query)
                if not ctrl_panel and not daily and not voice_playlist
                else None
            )
            voice_song = (
                self.extract_platform_voice_play_keyword(query)
                if not ctrl_panel
                and not daily
                and not voice_playlist
                and not voice_artist
                else None
            )
            if daily:
                opvalue, oparg = "platform_daily_play", ""
            elif voice_playlist:
                opvalue, oparg = "platform_voice_playlist_play", voice_playlist
            elif voice_artist:
                opvalue, oparg = "platform_voice_artist_play", voice_artist
            elif voice_song:
                opvalue, oparg = "platform_voice_play", voice_song
            else:
                opvalue, oparg = self.match_cmd(device, query, ctrl_panel)
                # 在线音乐模式不允许语音命令回落到本地曲库播放入口。
                if opvalue in {
                    "play",
                    "playlocal",
                    "search_play",
                    "search_playlocal",
                    "singer_play",
                    "online_play",
                    "play_music_list",
                    "play_music_list_index",
                    "select_index",
                    "gen_music_list",
                    "add_to_favorites",
                    "del_from_favorites",
                    "cmd_del_music",
                }:
                    self.log.info("在线音乐模式已拦截本地曲库语音命令：%s", query)
                    return
            if not opvalue:
                # 未匹配到命令，等待后检查是否需要重播
                await asyncio.sleep(1)
                await device.check_replay()
                return

            # 执行命令前先停止小爱，避免播放"不支持"提示
            if opvalue not in {
                "play_next",
                "play_prev",
                "set_play_type_one",
                "set_play_type_all",
                "set_play_type_rnd",
                "set_play_type_sin",
                "set_play_type_seq",
            }:
                await device.group_force_stop_xiaoai()

            # 执行命令
            func = getattr(self.xiaomusic, opvalue)
            await func(did=did, arg1=oparg)

        except Exception as e:
            self.log.exception(f"Execption {e}")

    def match_cmd(self, device, query, ctrl_panel):
        """匹配命令

        根据用户输入的查询字符串，匹配对应的命令和参数。

        匹配策略：
        1. 优先完全匹配
        2. 然后按配置的优先级顺序进行模糊匹配
        3. 检查是否在激活命令列表中

        Args:
            device: 设备
            query: 用户查询字符串
            ctrl_panel: 是否来自控制面板

        Returns:
            tuple: (命令值, 命令参数)，未匹配返回 (None, None)
        """
        # 检查是否有待选择的歌曲
        if device._pending_selection:
            patternarg = r"^第?([零一二三四五六七八九十百千万亿]+)[个首条集]$"
            matcharg = re.match(patternarg, query)
            if matcharg:
                self.log.info(f"匹配到选择指令. query:{query}")
                return "select_index", query

        # 优先处理完全匹配
        opvalue = self.check_full_match_cmd(device, query, ctrl_panel)
        if opvalue:
            self.log.info(f"完全匹配指令. query:{query} opvalue:{opvalue}")
            # 自定义口令
            if opvalue.startswith("exec#"):
                code = opvalue.split("#", 1)[1]
                return "exec", code
            return opvalue, ""

        # 按优先级顺序进行模糊匹配
        for opkey in self.config.key_match_order:
            patternarg = rf"(.*){opkey}(.*)"
            # 匹配参数
            matcharg = re.match(patternarg, query)
            if not matcharg:
                continue

            argpre = matcharg.groups()[0]
            argafter = matcharg.groups()[1]
            self.log.debug(
                "matcharg. opkey:%s, argpre:%s, argafter:%s",
                opkey,
                argpre,
                argafter,
            )

            # 根据配置决定参数位置
            oparg = argafter
            if opkey in KEY_WORD_ARG_BEFORE_DICT:
                oparg = argpre

            opvalue = self.config.key_word_dict.get(opkey)

            # 检查是否在激活命令中
            active_cmd_arr = self.config.get_active_cmd_arr()
            if (
                not ctrl_panel
                and not device.is_playing
                and active_cmd_arr
                and opvalue not in active_cmd_arr
                and opkey not in active_cmd_arr
            ):
                self.log.info(f"不在激活命令中 {opvalue}")
                continue

            self.log.info(f"匹配到指令. opkey:{opkey} opvalue:{opvalue} oparg:{oparg}")

            # 自定义口令
            if opvalue.startswith("exec#"):
                code = opvalue.split("#", 1)[1]
                return "exec", code
            return opvalue, oparg

        self.log.info(f"未匹配到指令 {query} {ctrl_panel}")
        return None, None

    def check_full_match_cmd(self, device, query, ctrl_panel):
        """检查是否完全匹配命令

        检查查询字符串是否与配置的命令关键词完全一致。

        Args:
            device: 设备
            query: 用户查询字符串
            ctrl_panel: 是否来自控制面板

        Returns:
            str: 匹配的命令值，未匹配返回 None
        """
        if query not in self.config.key_match_order:
            return None

        active_cmd_arr = self.config.get_active_cmd_arr()
        opvalue = self.config.key_word_dict.get(query)
        # 控制面板/正在播放时允许执行/是否在激活命令中
        if (
            ctrl_panel
            or device.is_playing
            or not active_cmd_arr
            or opvalue in active_cmd_arr
        ):
            return opvalue
