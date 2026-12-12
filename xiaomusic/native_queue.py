"""Build and track a speaker-native queue for online music."""

import asyncio
import json
import secrets


async def build_native_queue(songs, device, base_url):
    """Resolve display identities, while keeping audio URLs fresh until requested."""
    limiter = asyncio.Semaphore(8)

    async def lookup(song):
        title = str(song.get("title") or "").strip()
        artist = str(song.get("artist") or "").strip()
        name = f"{title}-{artist}" if artist else title
        async with limiter:
            return await device._get_audio_id(name, hide_unmatched=True)

    ids = [
        str(value) for value in await asyncio.gather(*(lookup(song) for song in songs))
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
