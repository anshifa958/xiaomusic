"""WebSocket 相关功能"""

import asyncio
import json
import secrets
import time

import jwt
from fastapi import (
    APIRouter,
    Depends,
    WebSocket,
    WebSocketDisconnect,
)

from xiaomusic.api.dependencies import (
    verification,
    xiaomusic,
)

router = APIRouter()

# JWT 配置
# 使用固定的 secret 避免重启后 token 失效
# 在生产环境中应该从环境变量或配置文件读取
JWT_SECRET = secrets.token_urlsafe(32)
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_SECONDS = 60 * 5  # 5 分钟有效期（足够前端连接和重连）


@router.get("/generate_ws_token")
def generate_ws_token(
    did: str = "",
    _: bool = Depends(verification),  # 复用 HTTP Basic 验证
):
    # 允许空 did，用于全局监控
    payload = {
        "did": did,
        "exp": time.time() + JWT_EXPIRE_SECONDS,
        "iat": time.time(),
    }

    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

    return {
        "token": token,
        "expire_in": JWT_EXPIRE_SECONDS,
    }


@router.websocket("/ws/playingmusic")
async def ws_playingmusic(websocket: WebSocket):
    """WebSocket 播放状态推送"""
    token = websocket.query_params.get("token")
    if not token:
        await websocket.close(code=1008, reason="Missing token")
        return

    try:
        # 解码 JWT（自动校验签名 + 是否过期）
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        did = payload.get("did", "")

        # 允许空 did（用于全局监控），但需要检查设备是否存在
        if did and not xiaomusic.did_exist(did):
            await websocket.close(code=1003, reason="Did not exist")
            return

        await websocket.accept()
        speaker_mode = xiaomusic._platform_saved_mode(did) if did else "all"
        last_mode_sync = 0.0

        # 开始推送状态
        while True:
            await xiaomusic.sync_platform_position(did)
            online = xiaomusic.platform_playback_status(did)
            if (
                did
                and not online.get("transitioning")
                and time.monotonic() - last_mode_sync >= 5
            ):
                queue = xiaomusic._platform_queues.get(did)
                mode_revision = (queue or {}).get("mode_revision", 0)
                mode = await xiaomusic._platform_detect_mode(did, speaker_mode)
                # Ignore observations made while a queue is being replaced.
                if (
                    xiaomusic._platform_queues.get(did) is queue
                    and not (queue or {}).get("transitioning")
                    and (queue or {}).get("mode_revision", 0) == mode_revision
                ):
                    speaker_mode = mode
                    if queue is not None and queue.get("mode") != mode:
                        queue["mode"] = mode
                        xiaomusic._platform_remember_mode(did, mode)
                    online = xiaomusic.platform_playback_status(did)
                last_mode_sync = time.monotonic()
            if not online.get("active"):
                online["mode"] = speaker_mode
            is_playing = xiaomusic.isplaying(did)
            cur_music = xiaomusic.playingmusic(did)
            cur_playlist = xiaomusic.get_cur_play_list(did)
            offset, duration = xiaomusic.get_offset_duration(did)
            if online["active"]:
                is_playing = online["playing"]
                cur_music = online["title"]
                cur_playlist = online.get("playlist", "")
                offset, duration = online["offset"], online["duration"]

            await websocket.send_text(
                json.dumps(
                    {
                        "ret": "OK",
                        "is_playing": is_playing,
                        "cur_music": cur_music,
                        "cur_playlist": cur_playlist,
                        "offset": offset,
                        "duration": duration,
                        "online": online,
                    }
                )
            )
            await asyncio.sleep(1)

    except jwt.ExpiredSignatureError:
        await websocket.close(code=1008, reason="Token expired")
    except jwt.InvalidTokenError:
        await websocket.close(code=1008, reason="Invalid token")
    except WebSocketDisconnect:
        print(f"WebSocket disconnected: {did}")
    except Exception as e:
        print(f"Error: {e}")
        await websocket.close()
