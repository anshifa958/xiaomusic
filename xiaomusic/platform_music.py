"""QQ Music / NetEase Cloud Music streaming bridge.

The upstream music APIs are community-maintained services. This module only
resolves metadata and temporary playback URLs; it never downloads audio files.
"""

import asyncio
import base64
import io
import json
import logging
import os
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, urljoin

import aiohttp
import qrcode

from xiaomusic.music_matching import artists_match, is_known_preview_url

LOG = logging.getLogger(__name__)


class PlatformMusicService:
    PROVIDERS = {"qq", "netease"}

    def __init__(self):
        self._qr_sessions = {}
        self._qr_lock = asyncio.Lock()
        self._timeout = aiohttp.ClientTimeout(total=20)

    def _base_url(self, provider):
        env_name = (
            "XIAOMUSIC_QQ_API_URL" if provider == "qq" else "XIAOMUSIC_NETEASE_API_URL"
        )
        default = (
            "http://qq-music-api:3200"
            if provider == "qq"
            else "http://netease-api:3000"
        )
        return os.getenv(env_name, default).rstrip("/") + "/"

    def _auth_file(self, provider):
        conf_path = os.getenv("XIAOMUSIC_CONF_PATH", "conf")
        path = Path(conf_path) / "platform_auth"
        path.mkdir(parents=True, exist_ok=True)
        return path / f"{provider}.json"

    def _load_auth(self, provider):
        path = self._auth_file(provider)
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_auth(self, provider, data):
        path = self._auth_file(provider)
        temp_path = path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.chmod(temp_path, 0o600)
        temp_path.replace(path)

    @staticmethod
    def _cookie_pairs(cookie):
        pairs = (part.strip().partition("=") for part in cookie.split(";"))
        return {key: value for key, separator, value in pairs if key and separator}

    def _response_cookies(self, headers):
        pairs = (item.split(";", 1)[0] for item in headers.getall("Set-Cookie", []))
        return self._cookie_pairs("; ".join(pairs))

    def _merge_cookies(self, cookie, updates):
        return "; ".join(
            f"{key}={value}"
            for key, value in (self._cookie_pairs(cookie) | updates).items()
        )

    def _save_auth_if_current(self, provider, original, updated):
        if updated != original and self._load_auth(provider) == original:
            self._save_auth(provider, updated)

    async def _renew_netease_login(self, auth):
        base_url = self._base_url("netease")
        # The sidecar logs request URLs. Keep the login cookie in the header.
        headers = {"Cookie": auth["cookie"], "X-Apicache-Bypass": "1"}
        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            async with session.post(
                urljoin(base_url, "login/refresh"), headers=headers
            ) as response:
                payload = await response.json(content_type=None)
                if payload.get("code") == 301:
                    return 301
                if response.status != 200 or payload.get("code") != 200:
                    return None
                updates = self._response_cookies(response.headers)

            if updates.get("MUSIC_U"):
                updated = {
                    **auth,
                    "cookie": self._merge_cookies(auth["cookie"], updates),
                }
                self._save_auth_if_current("netease", auth, updated)
                return 200

            if payload.get("bizCode") in (201, "201"):
                # The refresh was accepted without replacing MUSIC_U. Verify the
                # same cookie against the account endpoint before keeping it.
                async with session.get(
                    urljoin(base_url, "login/status"), headers=headers
                ) as response:
                    data = self._data(await response.json(content_type=None))
                    if response.status == 200 and (
                        data.get("account") or data.get("profile")
                    ):
                        return 201
        return None

    async def _keep_login_current(self, provider, interval):
        expired_netease_token = None
        while True:
            delay = interval
            try:
                auth = self._load_auth(provider)
                cookies = self._cookie_pairs(auth.get("cookie", ""))
                if provider == "qq" and (
                    auth.get("session_token") or cookies.get("qqmusic_session")
                ):
                    # Resolving the stored QQ session refreshes eligible credentials near expiry.
                    status = await self.login_status(provider)
                    if not status["service_available"]:
                        delay = 15 * 60
                        LOG.warning("QQ 音乐登录状态检查失败，稍后重试")
                elif provider == "netease":
                    token = cookies.get("MUSIC_U")
                    if token and token != expired_netease_token:
                        code = await self._renew_netease_login(auth)
                        if code == 301:
                            expired_netease_token = token
                            LOG.warning("网易云音乐登录已失效，请在首页重新扫码")
                        elif code == 201:
                            LOG.info("网易云音乐接受刷新，继续使用已验证的原凭证")
                        elif code != 200:
                            delay = 60 * 60
                            LOG.warning("网易云音乐续期结果未确认，稍后重试")
            except Exception as exc:
                delay = 15 * 60
                LOG.warning("%s 登录续期失败，将重试：%s", provider, type(exc).__name__)
            await asyncio.sleep(delay)

    async def keep_logins_current(self):
        await asyncio.gather(
            self._keep_login_current("qq", 60 * 60),
            self._keep_login_current("netease", 6 * 60 * 60),
        )

    async def _request(
        self,
        provider,
        endpoint,
        params=None,
        method="GET",
        body=None,
        *,
        use_auth=True,
        auth_verified=False,
    ):
        if provider not in self.PROVIDERS:
            raise ValueError("不支持的音乐平台")
        params = dict(params or {})
        auth = self._load_auth(provider) if use_auth else {}
        if (
            provider in self.PROVIDERS
            and auth
            and not auth_verified
            and not endpoint.startswith("/login/")
            and endpoint != "/logout"
        ):
            state = await self.login_status(provider)
            if not state.get("service_available") or not state.get("logged_in"):
                auth = {}
                use_auth = False
            else:
                auth = self._load_auth(provider)
                use_auth = bool(auth)
        headers = {"Accept": "application/json"}
        if provider == "qq":
            if auth.get("session_token"):
                headers["X-QQ-Session"] = auth["session_token"]
            if auth.get("cookie"):
                headers["Cookie"] = auth["cookie"]
        elif auth.get("cookie"):
            params.setdefault("cookie", auth["cookie"])

        url = urljoin(self._base_url(provider), endpoint.lstrip("/"))
        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            async with session.request(
                method, url, params=params, json=body, headers=headers
            ) as response:
                updates = self._response_cookies(response.headers)
                payload = await response.json(content_type=None)
                if response.status >= 400:
                    raise RuntimeError(
                        f"{provider} API HTTP {response.status}: "
                        f"{payload.get('message', payload.get('msg', '请求失败')) if isinstance(payload, dict) else '请求失败'}"
                    )
        if use_auth:
            updated = auth.copy()
            if updates:
                updated["cookie"] = self._merge_cookies(auth.get("cookie", ""), updates)

            data = payload.get("data") if isinstance(payload, dict) else None
            if provider == "qq" and isinstance(data, dict) and data.get("token"):
                updated["session_token"] = data["token"]
            if (
                provider == "netease"
                and isinstance(payload, dict)
                and payload.get("cookie")
            ):
                updated["cookie"] = payload["cookie"]
            self._save_auth_if_current(provider, auth, updated)
        return payload

    @staticmethod
    def _data(payload):
        return payload.get("data", payload) if isinstance(payload, dict) else {}

    @staticmethod
    def _extract_play_url(value):
        """Extract a plain HTTP(S) URL from known upstream response shapes."""
        if isinstance(value, str):
            return (
                value
                if value.startswith(("http://", "https://"))
                and not is_known_preview_url(value)
                else None
            )
        if isinstance(value, list):
            for item in value:
                found = PlatformMusicService._extract_play_url(item)
                if found:
                    return found
            return None
        if isinstance(value, dict):
            source = value.get("source")
            trial = value.get("freeTimeTrialPrivilege")
            if (
                value.get("preview") is True
                or value.get("freeTrialInfo")
                or (isinstance(source, dict) and source.get("kind") == "preview")
                or (isinstance(trial, dict) and trial.get("resConsumable"))
            ):
                return None
            for key in ("url", "playUrl", "play_url", "songUrl", "song_url"):
                if key in value:
                    found = PlatformMusicService._extract_play_url(value[key])
                    if found:
                        return found
            for item in value.values():
                found = PlatformMusicService._extract_play_url(item)
                if found:
                    return found
        return None

    @staticmethod
    def _format_artists(value):
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            names = []
            for artist in value:
                if isinstance(artist, dict):
                    name = artist.get("name") or artist.get("title")
                else:
                    name = str(artist)
                if name:
                    names.append(str(name))
            return " / ".join(names)
        if isinstance(value, dict):
            return str(value.get("name") or value.get("title") or "")
        return ""

    @staticmethod
    def _qr_image(payload):
        data = PlatformMusicService._data(payload)
        if isinstance(data, dict):
            for key in ("qrimg", "qrcode", "qrImage", "qr"):
                value = data.get(key)
                if isinstance(value, str) and value:
                    if value.startswith(("data:image/", "https://", "http://")):
                        return value
                    return "data:image/png;base64," + value
            for key in ("url", "qrurl", "loginUrl"):
                value = data.get(key)
                if isinstance(value, str) and value:
                    qr = qrcode.QRCode(box_size=7, border=2)
                    qr.add_data(value)
                    qr.make(fit=True)
                    image = qr.make_image(fill_color="black", back_color="white")
                    buffer = io.BytesIO()
                    image.save(buffer, format="PNG")
                    return (
                        "data:image/png;base64,"
                        + base64.b64encode(buffer.getvalue()).decode()
                    )
        return ""

    async def create_qr(self, provider):
        if provider == "netease":
            key_result = await self._request(
                provider, "/login/qr/key", {"timestamp": int(time.time() * 1000)}
            )
            key_data = self._data(key_result)
            key = key_data.get("unikey") or key_data.get("key")
            if not key:
                raise RuntimeError("网易云音乐没有返回二维码 key")
            qr_result = await self._request(
                provider,
                "/login/qr/create",
                {"key": key, "qrimg": "true", "timestamp": int(time.time() * 1000)},
            )
        elif provider == "qq":
            await self._request(provider, "/login/channels")
            key_result = await self._request(
                provider, "/login/qr/key", {"channel": "qqmusic"}
            )
            key_data = self._data(key_result)
            key = key_data.get("unikey") or key_data.get("key")
            if not key:
                raise RuntimeError("QQ 音乐 API 没有返回二维码 key")
            qr_result = await self._request(provider, "/login/qr/create", {"key": key})
        else:
            raise ValueError("不支持的音乐平台")

        qr_image = self._qr_image(qr_result)
        if not qr_image:
            raise RuntimeError("音乐平台没有返回可显示的二维码")
        async with self._qr_lock:
            self._qr_sessions[(provider, str(key))] = time.time()
        return {
            "success": True,
            "provider": provider,
            "key": str(key),
            "qr_image": qr_image,
        }

    async def check_qr(self, provider, key):
        if (provider, str(key)) not in self._qr_sessions:
            raise ValueError("二维码不存在或已过期，请重新生成")
        if provider == "netease":
            payload = await self._request(
                provider,
                "/login/qr/check",
                {"key": key, "timestamp": int(time.time() * 1000)},
            )
            status = payload.get("code", self._data(payload).get("code"))
            if status == 803:
                data = self._data(payload)
                cookie = payload.get("cookie") or data.get("cookie")
                if cookie:
                    auth = self._load_auth(provider)
                    auth["cookie"] = cookie
                    self._save_auth(provider, auth)
        else:
            payload = await self._request(provider, "/login/qr/check", {"key": key})
            data = self._data(payload)
            status = data.get("code", payload.get("code"))
            if status == 803:
                token = data.get("token") or payload.get("token")
                if token:
                    auth = self._load_auth(provider)
                    auth["session_token"] = token
                    self._save_auth(provider, auth)
        if status == 803:
            self._qr_sessions.pop((provider, str(key)), None)
        if status == 800:
            self._qr_sessions.pop((provider, str(key)), None)
        return {
            "success": True,
            "provider": provider,
            "code": status,
            "message": {
                801: "等待扫码",
                802: "已扫码，请在手机上确认",
                803: "登录成功",
                800: "二维码已过期",
            }.get(status, "登录状态未知"),
        }

    async def login_status(self, provider):
        try:
            if provider == "qq":
                payload = await self._request(provider, "/login/status")
                data = self._data(payload)
                profile = data.get("profile")
                profile_id = (
                    profile.get("musicid") if isinstance(profile, dict) else None
                )
                logged_in = bool(
                    data.get("loggedIn")
                    or data.get("logged_in")
                    or data.get("uin")
                    or (profile_id and str(profile_id) != "0")
                )
            else:
                payload = await self._request(provider, "/login/status")
                data = self._data(payload)
                logged_in = bool(
                    data.get("account") or data.get("profile") or data.get("loggedIn")
                )
            return {
                "success": True,
                "provider": provider,
                "service_available": True,
                "logged_in": logged_in,
            }
        except Exception as exc:
            return {
                "success": True,
                "provider": provider,
                "service_available": False,
                "logged_in": False,
                "message": str(exc),
            }

    async def logout(self, provider):
        if provider == "qq":
            await self._request(provider, "/logout")
        elif provider == "netease":
            await self._request(provider, "/logout")
        else:
            raise ValueError("不支持的音乐平台")
        path = self._auth_file(provider)
        if path.exists():
            path.unlink()
        return {"success": True}

    async def search(self, provider, keyword, page=1, limit=20):
        if not keyword.strip():
            return {"success": False, "error": "请输入歌曲名称"}
        if provider not in self.PROVIDERS:
            raise ValueError("不支持的音乐平台")
        status = await self.login_status(provider)
        if not status.get("service_available"):
            raise RuntimeError(f"{provider} 登录状态检查失败")
        use_auth = bool(status.get("logged_in"))
        if provider == "qq":
            params = {
                "keyword": keyword,
                "type": "song",
                "page": page,
                "limit": min(limit, 20),
            }
            try:
                payload = await self._request(
                    provider,
                    "/search",
                    params,
                    use_auth=use_auth,
                    auth_verified=use_auth,
                )
            except (RuntimeError, aiohttp.ClientError, asyncio.TimeoutError):
                payload = await self._request(
                    provider,
                    "/search",
                    params,
                    use_auth=use_auth,
                    auth_verified=use_auth,
                )
            data = self._data(payload)
            items = data.get("items") or data.get("list") or []
            total = data.get("total", len(items))
            songs = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                songs.append(
                    {
                        "id": str(
                            item.get("songmid")
                            or item.get("mid")
                            or item.get("id")
                            or ""
                        ),
                        "qq_numeric_id": str(item.get("id") or ""),
                        "title": item.get("name") or item.get("title") or "",
                        "artist": self._format_artists(
                            item.get("singerName")
                            or item.get("singer")
                            or item.get("artist")
                            or ""
                        ),
                        "album": item.get("albumName") or item.get("album") or "",
                        "cover": item.get("cover") or item.get("pic") or "",
                        "duration": item.get("interval") or item.get("duration") or 0,
                        "provider": provider,
                    }
                )
        else:
            offset = max(page - 1, 0) * limit
            params = {"keywords": keyword, "type": 1, "limit": limit, "offset": offset}
            try:
                payload = await self._request(
                    provider,
                    "/cloudsearch",
                    params,
                    use_auth=use_auth,
                    auth_verified=use_auth,
                )
            except (RuntimeError, aiohttp.ClientError, asyncio.TimeoutError):
                payload = await self._request(
                    provider,
                    "/cloudsearch",
                    params,
                    use_auth=use_auth,
                    auth_verified=use_auth,
                )
            data = self._data(payload)
            result = data.get("result", data) if isinstance(data, dict) else {}
            raw_songs = result.get("songs", []) if isinstance(result, dict) else []
            total = (
                result.get("songCount", len(raw_songs))
                if isinstance(result, dict)
                else len(raw_songs)
            )
            songs = []
            for item in raw_songs:
                artists = item.get("ar") or item.get("artists") or []
                album = item.get("al") or item.get("album") or {}
                songs.append(
                    {
                        "id": str(item.get("id", "")),
                        "title": item.get("name", ""),
                        "artist": " / ".join(
                            a.get("name", "") for a in artists if isinstance(a, dict)
                        ),
                        "album": album.get("name", "")
                        if isinstance(album, dict)
                        else "",
                        "cover": album.get("picUrl", "")
                        if isinstance(album, dict)
                        else "",
                        "duration": item.get("dt", item.get("duration", 0)),
                        "provider": provider,
                    }
                )
        return {"success": True, "provider": provider, "total": total, "data": songs}

    async def song_detail(self, provider, song_id):
        if not song_id:
            raise ValueError("缺少歌曲 ID")
        if provider == "netease":
            payload = await self._request(
                "netease", "/song/detail", {"ids": str(song_id)}
            )
            songs = payload.get("songs", []) if isinstance(payload, dict) else []
            if not songs:
                raise RuntimeError("网易云没有返回歌曲详情")
            item = songs[0]
            artists = item.get("ar") or item.get("artists") or []
            duration = item.get("dt", item.get("duration", 0))
        elif provider == "qq":
            payload = await self._request(
                "qq", f"/getSongInfo/{quote(str(song_id), safe='')}"
            )
            data = payload.get("response", {}).get("songinfo", {}).get("data", {})
            item = data.get("track_info", {}) if isinstance(data, dict) else {}
            if not item:
                raise RuntimeError("QQ 音乐没有返回歌曲详情")
            artists = (
                item.get("singer") or item.get("singerName") or item.get("artist") or []
            )
            duration = item.get("interval") or item.get("duration") or 0
        else:
            raise ValueError("不支持的音乐平台")
        return {
            "id": str(song_id),
            "qq_numeric_id": str(item.get("id") or "") if provider == "qq" else "",
            "title": item.get("name") or item.get("title") or "",
            "artist": self._format_artists(artists),
            "duration": duration,
            "provider": provider,
        }

    async def daily_recommendations(self):
        payload = await self._request(
            "netease", "/recommend/songs", {"timestamp": int(time.time() * 1000)}
        )
        data = self._data(payload)
        items = data.get("dailySongs", []) if isinstance(data, dict) else []
        songs = []
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            album = item.get("al") or item.get("album") or {}
            songs.append(
                {
                    "id": str(item["id"]),
                    "title": item.get("name", ""),
                    "artist": self._format_artists(
                        item.get("ar") or item.get("artists") or []
                    ),
                    "cover": album.get("picUrl", "") if isinstance(album, dict) else "",
                    "duration": item.get("dt", item.get("duration", 0)),
                    "provider": "netease",
                }
            )
        if not songs:
            raise RuntimeError("网易云未返回每日推荐，请确认账号已登录")
        return songs

    async def get_play_url(self, provider, song_id, song=None):
        from xiaomusic.lx_sources import lx_sources

        try:
            return await self._get_platform_play_url(provider, song_id, song)
        except Exception as original:
            if provider not in self.PROVIDERS or not song_id:
                raise

            details = dict(song or {})
            details["id"] = song_id
            if not details.get("title") or not details.get("artist"):
                try:
                    details.update(await self.song_detail(provider, song_id))
                except Exception:
                    pass
            alternate = "netease" if provider == "qq" else "qq"
            alternate_song = None
            title = str(details.get("title") or "").strip()
            artist = str(details.get("artist") or "").strip()
            if title and artist:
                try:
                    results = await self.search(
                        alternate, f"{title} {artist}", page=1, limit=20
                    )
                    candidates = [
                        s
                        for s in results.get("data", [])
                        if self._same_song(details, provider, s, alternate)
                    ]
                    if len(candidates) == 1:
                        alternate_song = candidates[0]
                        return await self._get_platform_play_url(
                            alternate, alternate_song["id"], alternate_song
                        )
                except Exception:
                    pass
            try:
                url = await lx_sources.resolve(provider, details)
            except Exception:
                url = None
            if url:
                return url
            if alternate_song:
                try:
                    url = await lx_sources.resolve(alternate, alternate_song)
                except Exception:
                    url = None
                if url:
                    return url
            raise original

    @staticmethod
    def _same_song(original, original_provider, candidate, candidate_provider):
        def title_key(value):
            return re.sub(
                r"\s+", "", unicodedata.normalize("NFKC", str(value or "")).casefold()
            )

        if not candidate.get("id") or not title_key(original.get("title")):
            return False
        if title_key(original.get("title")) != title_key(candidate.get("title")):
            return False
        if not artists_match(
            original.get("artist"), candidate.get("artist"), partial=False
        ):
            return False
        try:
            left = float(original.get("duration") or 0)
            right = float(candidate.get("duration") or 0)
            if original_provider == "netease" or left > 1000:
                left /= 1000
            if candidate_provider == "netease" or right > 1000:
                right /= 1000
            return not (left and right) or abs(left - right) <= 8
        except (TypeError, ValueError):
            return False

    async def _get_platform_play_url(self, provider, song_id, song=None):
        from xiaomusic.lx_sources import lx_sources

        if not song_id:
            raise ValueError("缺少歌曲 ID")
        if provider == "qq":
            attempts = [
                (f"/getMusicPlay/{song_id}", {"quality": quality}, quality == "flac")
                for quality in ("flac", "320", "128")
            ]
        elif provider == "netease":
            attempts = [
                ("/song/url/v1", {"id": song_id, "level": "lossless"}, True),
                ("/song/url/v1", {"id": song_id, "level": "exhigh"}, False),
                ("/song/url", {"id": song_id, "br": 320000}, False),
            ]
        else:
            raise ValueError("不支持的音乐平台")
        for endpoint, params, require_flac in attempts:
            try:
                payload = await self._request(provider, endpoint, params)
                url = self._extract_play_url(self._data(payload))
                if not url:
                    continue
                if not await lx_sources.validate_audio(url, expected_flac=require_flac):
                    continue
                if await lx_sources.duration_matches(url, provider, song):
                    return url
            except Exception:
                continue
        raise RuntimeError("平台未返回可播放链接，可能是版权、会员、地区或曲目限制")

    @staticmethod
    def _playlist_items(payload, provider):
        data = PlatformMusicService._data(payload)
        if isinstance(data, dict):
            for key in ("list", "vlist", "playlists", "playlist", "items"):
                if isinstance(data.get(key), list):
                    return data[key]
            if provider == "netease":
                result = data.get("playlist") or data.get("data")
                if isinstance(result, list):
                    return result
        if isinstance(data, list):
            return data
        return []

    @staticmethod
    def _normalize_playlist(item, provider):
        if not isinstance(item, dict):
            return None
        if provider == "qq":
            pid = (
                item.get("tid")
                or item.get("id")
                or item.get("dirid")
                or item.get("dirId")
            )
            name = (
                item.get("title")
                or item.get("name")
                or item.get("dissname")
                or item.get("dirName")
            )
            cover = (
                item.get("cover")
                or item.get("imgurl")
                or item.get("picurl")
                or item.get("picUrl")
            )
            count = (
                item.get("song_count")
                or item.get("songnum")
                or item.get("songNum")
                or 0
            )
        else:
            pid = item.get("id") or item.get("playlistId")
            name = item.get("name") or item.get("title")
            cover = item.get("coverImgUrl") or item.get("cover") or ""
            count = item.get("trackCount") or item.get("songCount") or 0
        if pid is None or not name:
            return None
        return {
            "id": str(pid),
            "name": str(name),
            "cover": cover or "",
            "count": count,
            "provider": provider,
        }

    async def list_playlists(self, provider):
        if provider == "qq":
            payload = await self._request(provider, "/user/playlist")
            items = list(self._playlist_items(payload, provider))
            offsets = set()
            while payload.get("more"):
                offset = payload.get("nextFavoriteOffset")
                if (
                    not isinstance(offset, int)
                    or offset <= 0
                    or offset in offsets
                    or len(offsets) >= 100
                ):
                    raise RuntimeError("QQ 音乐歌单未能完整读取，请稍后重试")
                offsets.add(offset)
                payload = await self._request(
                    provider, "/user/playlist", {"favoriteOffset": offset}
                )
                items.extend(self._playlist_items(payload, provider))
        elif provider == "netease":
            status = await self._request(
                provider, "/login/status", {"timestamp": time.time_ns() // 1_000_000}
            )
            account = self._data(status).get("account") or {}
            uid = account.get("id") or account.get("userId")
            if not uid:
                raise RuntimeError("网易云账号未登录或未返回用户 ID")
            payload = await self._request(
                provider,
                "/user/playlist",
                {"uid": uid, "limit": 1000, "timestamp": time.time_ns() // 1_000_000},
            )
            items = self._playlist_items(payload, provider)
        else:
            raise ValueError("不支持的音乐平台")
        playlists = [self._normalize_playlist(item, provider) for item in items]
        unique = {}
        for playlist in playlists:
            if playlist:
                unique[playlist["id"]] = playlist
        return {
            "success": True,
            "provider": provider,
            "data": list(unique.values()),
        }

    async def playlist_detail(self, provider, playlist_id):
        if not playlist_id:
            raise ValueError("缺少歌单 ID")
        if provider == "qq":

            async def fetch_page(offset):
                return await self._request(
                    provider,
                    "/user/playlist-detail",
                    {"tid": playlist_id, "offset": offset, "limit": 100},
                )

            def page_songs(payload):
                data = self._data(payload)
                if isinstance(data, dict):
                    return (
                        data.get("songlist")
                        or data.get("songList")
                        or data.get("list")
                        or data.get("songs")
                        or []
                    )
                return data if isinstance(data, list) else []

            payload = await fetch_page(0)
            raw = list(page_songs(payload))
            total = int(payload.get("total") or 0) if isinstance(payload, dict) else 0
            if total > 10000:
                raise RuntimeError("QQ 音乐歌单歌曲过多，未能完整读取")
            if isinstance(payload, dict) and payload.get("more"):
                if not raw:
                    raise RuntimeError("QQ 音乐歌单分页信息不完整")
                if total:
                    step = len(raw)
                    limit = asyncio.Semaphore(16)

                    async def bounded_page(offset):
                        async with limit:
                            return offset, await fetch_page(offset)

                    pages = await asyncio.gather(
                        *(bounded_page(offset) for offset in range(step, total, step))
                    )
                    for offset, page in pages:
                        batch = page_songs(page)
                        if len(batch) != min(step, total - offset):
                            raise RuntimeError(
                                "QQ 音乐歌单歌曲未能完整读取，请稍后重试"
                            )
                        raw.extend(batch)
                else:
                    for _ in range(100):
                        payload = await fetch_page(len(raw))
                        batch = page_songs(payload)
                        if not batch:
                            raise RuntimeError(
                                "QQ 音乐歌单歌曲未能完整读取，请稍后重试"
                            )
                        raw.extend(batch)
                        if not payload.get("more"):
                            break
                    else:
                        raise RuntimeError("QQ 音乐歌单歌曲过多，未能完整读取")
            if total and len(raw) != total:
                raise RuntimeError("QQ 音乐歌单歌曲未能完整读取，请稍后重试")
            songs = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                song_id = item.get("songmid") or item.get("mid") or item.get("id")
                if song_id:
                    songs.append(
                        {
                            "id": str(song_id),
                            "qq_numeric_id": str(item.get("id") or ""),
                            "title": item.get("name") or item.get("title") or "",
                            "artist": self._format_artists(
                                item.get("singer")
                                or item.get("singerName")
                                or item.get("artist")
                                or ""
                            ),
                            "cover": item.get("cover") or "",
                            "duration": item.get("interval")
                            or item.get("duration")
                            or 0,
                            "provider": provider,
                        }
                    )
        elif provider == "netease":
            payload = await self._request(
                provider, "/playlist/detail", {"id": playlist_id}
            )
            data = self._data(payload)
            playlist = data.get("playlist", data) if isinstance(data, dict) else {}
            raw = playlist.get("tracks", []) if isinstance(playlist, dict) else []
            songs = []
            for item in raw:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                album = item.get("al") or {}
                songs.append(
                    {
                        "id": str(item["id"]),
                        "title": item.get("name", ""),
                        "artist": self._format_artists(item.get("ar") or []),
                        "cover": album.get("picUrl", "")
                        if isinstance(album, dict)
                        else "",
                        "duration": item.get("dt", 0),
                        "provider": provider,
                    }
                )
        else:
            raise ValueError("不支持的音乐平台")
        return {
            "success": True,
            "provider": provider,
            "playlist_id": str(playlist_id),
            "data": songs,
        }


platform_music_service = PlatformMusicService()
