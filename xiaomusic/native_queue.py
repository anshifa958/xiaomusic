"""Build and track a speaker-native queue for online music."""

import asyncio
import json
import secrets
import string

import aiohttp


def match_qq_playlist(songs, tracks):
    """Use source IDs first; only use position after the ordering is verified."""
    by_origin = {}
    for track in tracks:
        if track.get("origin") == "xiaowei" and track.get("originSongID"):
            by_origin.setdefault(str(track["originSongID"]), set()).add(
                str(track.get("audioID") or "")
            )
    anchors = 0
    ordered = len(songs) == len(tracks)
    if ordered:
        for song, track in zip(songs, tracks, strict=True):
            origin = str(track.get("originSongID") or "")
            if track.get("origin") == "xiaowei" and origin:
                if not song.get("qq_numeric_id") or origin != song["qq_numeric_id"]:
                    ordered = False
                    break
                anchors += 1
    result = []
    for index, song in enumerate(songs):
        candidates = by_origin.get(str(song.get("qq_numeric_id") or ""), set()) - {""}
        if len(candidates) == 1:
            result.append(next(iter(candidates)))
        elif not candidates and ordered and anchors:
            result.append(str(tracks[index].get("audioID") or "") or None)
        else:
            result.append(None)
    return result


async def get_playlist_tracks(provider, playlist_id, device, expected_count=0):
    if provider not in ("qq", "netease"):
        return None
    playlist_name = None
    if provider == "netease":
        from xiaomusic.platform_music import platform_music_service

        source = await platform_music_service.list_playlists("netease")
        matching = [
            item
            for item in source.get("data", [])
            if str(item.get("id")) == playlist_id
        ]
        if len(matching) != 1:
            return None
        playlist_name = matching[0].get("name")
    account = device.auth_manager.mina_service.account
    token = account.token
    cookies = {"userId": str(token["userId"]), "serviceToken": token["micoapi"][1]}

    async def get(url, params):
        params["requestId"] = "".join(
            secrets.choice(string.ascii_letters + string.digits) for _ in range(20)
        )
        async with account.session.get(
            url, params=params, cookies=cookies, timeout=aiohttp.ClientTimeout(total=15)
        ) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
            if data.get("code") != 0 or not isinstance(data.get("data"), dict):
                raise ValueError("小爱歌单接口返回异常")
            return data["data"]

    async def find_lists(kind):
        list_ids = set()
        page = 1
        while page <= 100:
            data = await get(
                "https://user-aibox.v.mitvos.com/musicCollect/getCollectedSonglists",
                {
                    "cp": "xiaowei" if provider == "qq" else "wangyiyun",
                    "type": kind,
                    "page": page,
                    "pageSize": 20,
                },
            )
            items = data.get("list") or []
            matches = [
                item
                for item in items
                if (
                    str(item.get("cpSonglistId")) == playlist_id
                    if provider == "qq"
                    else item.get("name") == playlist_name
                    and int(item.get("songCount") or 0) == expected_count
                )
            ]
            list_ids.update(str(item["id"]) for item in matches)
            if not items or page * 20 >= int(data.get("total") or 0):
                break
            page += 1
        return list_ids

    collections = await asyncio.gather(find_lists("0"), find_lists("1"))
    list_ids = set().union(*collections)
    if len(list_ids) != 1:
        return None
    list_id = next(iter(list_ids))

    async def fetch_page(offset):
        return await get(
            "https://content-aibox.v.mitvos.com/songList/getSongs",
            {"listId": list_id, "offset": offset, "count": 100},
        )

    first = await fetch_page(0)
    tracks = first.get("songList") or []
    total = int(first.get("songCount") or 0)
    step = len(tracks)
    if not step and total:
        raise ValueError("小爱歌单未能完整读取")
    if total > 50000:
        raise ValueError("小爱歌单页数超限")
    if total > step:
        if int(first.get("nextStartOffset") or 0) != step:
            raise ValueError("小爱歌单分页不连续")
        limit = asyncio.Semaphore(16)

        async def bounded_page(offset):
            async with limit:
                return offset, await fetch_page(offset)

        pages = await asyncio.gather(
            *(bounded_page(offset) for offset in range(step, total, step))
        )
        for offset, page in pages:
            batch = page.get("songList") or []
            if int(page.get("songCount") or 0) != total or len(batch) != min(
                step, total - offset
            ):
                raise ValueError("小爱歌单分页结果不完整")
            if offset + len(batch) < total and int(
                page.get("nextStartOffset") or 0
            ) != offset + len(batch):
                raise ValueError("小爱歌单分页不连续")
            tracks.extend(batch)
    return tracks


async def get_playlist_ids(songs, device):
    playlist_id = songs[0].get("source_playlist_id") if songs else None
    if not playlist_id:
        return [None] * len(songs)
    provider = songs[0].get("provider")
    pending = songs[0].pop("_playlist_tracks_task", None)
    tracks = (
        await pending
        if pending
        else await get_playlist_tracks(provider, playlist_id, device, len(songs))
    )
    if tracks is None:
        return [None] * len(songs)
    if provider == "qq":
        return match_qq_playlist(songs, tracks)
    if len(songs) != len(tracks):
        return [None] * len(songs)
    return [str(track.get("audioID") or "") or None for track in tracks]


async def build_native_queue(songs, device, base_url, cross_qq=False):
    """Resolve display identities, while keeping audio URLs fresh until requested."""
    limiter = asyncio.Semaphore(8)

    try:
        playlist_ids = await get_playlist_ids(songs, device)
    except Exception:
        playlist_ids = [None] * len(songs)

    async def lookup(song, playlist_audio_id):
        if playlist_audio_id:
            return playlist_audio_id
        title = str(song.get("title") or "").strip()
        artist = str(song.get("artist") or "").strip()
        name = f"{title}-{artist}" if artist else title
        async with limiter:
            return await device._get_audio_id(
                name,
                hide_unmatched=True,
                qq_numeric_id=str(song.get("qq_numeric_id") or ""),
                song_title=title,
                song_artist=artist,
                cross_qq=bool(cross_qq and song.get("_daily_recommendation")),
            )

    ids = [
        str(value)
        for value in await asyncio.gather(
            *(
                lookup(song, audio_id)
                for song, audio_id in zip(songs, playlist_ids, strict=True)
            )
        )
    ]
    reserved = set(ids)
    seen = set()
    for index, audio_id in enumerate(ids):
        if audio_id in seen:
            # startaudioid identifies an item by audio_id, so duplicate lookup
            # fallbacks otherwise start the first matching song in the queue.
            replacement = str(10**17 + secrets.randbelow(9 * 10**17))
            while replacement in reserved:
                replacement = str(10**17 + secrets.randbelow(9 * 10**17))
            ids[index] = replacement
            reserved.add(replacement)
        seen.add(ids[index])
    token = secrets.token_urlsafe(18)
    items = []
    for index, audio_id in enumerate(ids):
        items.append(
            {
                "item_id": {
                    "audio_id": str(audio_id),
                    "cp": {
                        "album_id": "-1",
                        "episode_index": index,
                        "id": str(355454500 + index),
                        "name": "xiaowei",
                    },
                },
                "stream": {"url": f"{base_url}/online-stream/{token}/{index}"},
            }
        )
    # A silent final item prevents the speaker looping the first track before
    # the server learns that a sequence has ended.
    sentinel_id = str(10**17 + secrets.randbelow(9 * 10**17))
    while sentinel_id in reserved:
        sentinel_id = str(10**17 + secrets.randbelow(9 * 10**17))
    items.append(
        {
            "item_id": {
                "audio_id": sentinel_id,
                "cp": {
                    "album_id": "-1",
                    "episode_index": len(items),
                    "id": str(355454500 + len(items)),
                    "name": "xiaowei",
                },
            },
            "stream": {"url": f"{base_url}/static/queue-end.mp3"},
        }
    )
    music = {
        "payload": {
            "audio_type": "MUSIC",
            "audio_items": items,
            "list_params": {
                "listId": "-1",
                "loadmore_offset": 0,
                "origin": "xiaowei",
                "type": "MUSIC",
            },
        },
        "play_behavior": "REPLACE_ALL",
    }
    return token, [str(audio_id) for audio_id in ids], sentinel_id, json.dumps(music)
