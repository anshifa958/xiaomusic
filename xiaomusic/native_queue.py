"""Build and track a speaker-native queue for online music."""

import asyncio
import json
import secrets


async def build_native_queue(songs, device, base_url):
    """Resolve display identities, while keeping audio URLs fresh until requested."""
    limiter = asyncio.Semaphore(3)

    async def lookup(song):
        title = str(song.get("title") or "").strip()
        artist = str(song.get("artist") or "").strip()
        name = f"{title}-{artist}" if artist else title
        async with limiter:
            return await device._get_audio_id(name)

    ids = await asyncio.gather(*(lookup(song) for song in songs))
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
    sentinel_id = next(
        (
            candidate
            for candidate in (
                "1582971365183456177",
                "1190010218144072412",
                "3173431226789790199",
            )
            if candidate not in ids
        ),
        None,
    )
    if sentinel_id is None:
        for name in ("晴天-周杰伦", "青花瓷-周杰伦", "稻香-周杰伦", "海阔天空-Beyond"):
            candidate = str(await device._get_audio_id(name))
            if candidate not in ids:
                sentinel_id = candidate
                break
    if sentinel_id is None:
        raise RuntimeError("无法创建音箱歌单结束标记")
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
